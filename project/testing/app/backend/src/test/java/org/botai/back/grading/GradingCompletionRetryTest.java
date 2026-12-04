package org.botai.back.grading;

import java.sql.SQLException;
import java.util.*;
import java.util.concurrent.atomic.AtomicInteger;
import org.botai.back.b2b.*;
import org.botai.back.catalog.*;
import org.botai.back.common.ApiException;
import org.botai.back.grading.port.GradingGateway;
import org.botai.back.media.MediaService;
import org.botai.back.media.port.ObjectStorage;
import org.botai.back.profile.ProfileService;
import org.botai.back.school.SchoolReviewService;
import org.junit.jupiter.api.*;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.dao.DataAccessResourceFailureException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.support.*;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

class GradingCompletionRetryTest {
    final UUID submission=UUID.randomUUID(), run=UUID.randomUUID(), image=UUID.randomUUID();
    final GradingWorker.Claim claim=new GradingWorker.Claim(submission,7);
    final SubmissionStore store=mock(SubmissionStore.class);
    final SubmissionService service=mock(SubmissionService.class);
    final JdbcTemplate db=mock(JdbcTemplate.class);
    final SubmissionOrigins origins=mock(SubmissionOrigins.class);
    final B2bGradingGateway gateway=mock(B2bGradingGateway.class);
    final ObjectStorage storage=mock(ObjectStorage.class);
    final PlatformTransactionManager manager=mock(PlatformTransactionManager.class);
    final TransactionTemplate tx=new TransactionTemplate(manager);
    final TaskSnapshot task=new TaskSnapshot(UUID.randomUUID(),UUID.randomUUID(),14,2,"Условие","7",null,List.of(),false);
    final GradingGateway.Response raw=new GradingGateway.Response(" \n{\"accepted\":true}\t","live","pin",null);
    final Map<String,Object> feedback=Map.of("schema_version","expert-review.v2");
    final AiResponseValidator.Validated result=new AiResponseValidator.Validated(true,2,null,feedback,false);
    final SubmissionStore.Row row=row("running");
    GradingWorker worker;
    AtomicInteger saves;

    SubmissionStore.Row row(String status){return new SubmissionStore.Row(submission,UUID.randomUUID(),null,null,null,null,task.taskVersionId(),0,0,status,null,"pin","live",false);}
    @BeforeEach void setup(){
        when(manager.getTransaction(any())).thenAnswer(invocation->new SimpleTransactionStatus());
        when(store.db()).thenReturn(db);
        when(store.row(eq(submission),isNull(),anyBoolean())).thenReturn(row);
        when(origins.b2b(submission)).thenReturn(true);
        when(origins.valid(submission,true)).thenReturn(true);
        when(origins.task(submission)).thenReturn(task);
        when(gateway.capabilities()).thenReturn(Map.of(14,new GradingGateway.Capability(14,2,true,"pin","live")));
        when(db.queryForList(startsWith("SELECT id,object_key"),eq(submission)))
            .thenReturn(List.of(Map.of("id",image,"object_key","source","mime_type","image/jpeg")));
        when(db.queryForObject(startsWith("SELECT count(*) FROM grading_jobs"),eq(Integer.class),eq(submission),eq(7L),eq("dispatching"))).thenReturn(1);
        when(storage.get("source",8*1024*1024)).thenReturn(new byte[]{1});
        when(gateway.grade(eq(run),eq(submission),eq(7L),eq(task),anyList(),eq("pin"),eq("live")))
            .thenReturn(new B2bGradingGateway.Validated(raw,result,task));
        worker=spy(new GradingWorker(store,service,mock(CatalogService.class),mock(ProfileService.class),storage,
            mock(GradingGateway.class),tx,mock(MediaService.class),false));
        ReflectionTestUtils.setField(worker,"origins",origins);
        ReflectionTestUtils.setField(worker,"b2b",mock(B2bConfig.class));
        ReflectionTestUtils.setField(worker,"b2bGateway",gateway);
        ReflectionTestUtils.setField(worker,"schoolReviews",mock(SchoolReviewService.class));
        doReturn(run).when(worker).dispatch(claim);
        saves=new AtomicInteger();
    }
    @AfterEach void cleanup(){worker.close();}
    RuntimeException databaseFailure(String state){return new DataAccessResourceFailureException("Synthetic database failure",new SQLException("Synthetic rollback",state));}
    void saving(org.mockito.stubbing.Answer<Void> answer){
        doAnswer(answer).when(service).result(eq(row),eq(true),eq(2),eq(2),same(feedback),isNull(),eq(false),eq(raw.exactJson()),eq("live"),eq("pin"));
    }
    void oneDispatch(){verify(gateway,times(1)).grade(eq(run),eq(submission),eq(7L),eq(task),anyList(),eq("pin"),eq("live"));}

    @ParameterizedTest @ValueSource(strings={"40001","40P01"})
    void definiteRollbackRetriesPersistenceWithSameResponseWithoutAnotherGatewayCall(String state){
        saving(invocation->{if(saves.incrementAndGet()==1)throw databaseFailure(state);return null;});
        worker.execute(claim);
        assertThat(saves).hasValue(2);oneDispatch();
        verify(manager,times(1)).rollback(any());
        verify(store,never()).terminal(any(),anyString(),anyString());
        verify(store,times(1)).event(eq(submission),eq("graded"),isNull(),any());
    }

    @Test void repeatedRollbackStopsAfterThreePersistenceAttemptsWithoutAnotherDispatch(){
        saving(invocation->{saves.incrementAndGet();throw databaseFailure("40001");});
        worker.execute(claim);
        assertThat(saves).hasValue(3);oneDispatch();
        verify(manager,times(3)).rollback(any());
        verify(store).terminal(row,"failed","unknown_after_dispatch");
    }

    @ParameterizedTest @ValueSource(strings={"08006","08007","40003","23505","55P03"})
    void connectionAmbiguousCommitConstraintsAndOtherDatabaseFailuresAreNotRetried(String state){
        saving(invocation->{saves.incrementAndGet();throw databaseFailure(state);});
        worker.execute(claim);
        assertThat(saves).hasValue(1);oneDispatch();
        verify(manager,times(1)).rollback(any());
        verify(store).terminal(row,"failed","unknown_after_dispatch");
    }

    @Test void validationAndUnknownRuntimeFailuresAreNotRetried(){
        for(RuntimeException failure:List.of(new ApiException(502,"invalid_ai_response","invalid"),new IllegalStateException("unexpected"))){
            saves.set(0);
            saving(invocation->{saves.incrementAndGet();throw failure;});
            assertThatThrownBy(()->worker.complete(claim,raw,result,task)).isSameAs(failure);
            assertThat(saves).hasValue(1);
        }
    }

    @Test void joinedOuterTransactionIsNeverRetried(){
        saving(invocation->{saves.incrementAndGet();throw databaseFailure("40001");});
        TransactionSynchronizationManager.setActualTransactionActive(true);
        try {
            assertThatThrownBy(()->worker.complete(claim,raw,result,task)).isInstanceOf(DataAccessResourceFailureException.class);
            assertThat(saves).hasValue(1);
        } finally {TransactionSynchronizationManager.setActualTransactionActive(false);}
    }

    @Test void cancellationBetweenAttemptsKeepsFencingAndDoesNotPublishLateResult(){
        saving(invocation->{saves.incrementAndGet();when(store.row(submission,null,true)).thenReturn(row("cancelled"));throw databaseFailure("40001");});
        worker.execute(claim);
        assertThat(saves).hasValue(1);oneDispatch();
        verify(store).event(eq(submission),eq("late_result_ignored"),isNull(),any());
        verify(store,never()).event(eq(submission),eq("graded"),isNull(),any());
        verify(store,never()).terminal(any(),anyString(),anyString());
    }

    @Test void expiredFenceBetweenAttemptsDoesNotPublishLateResult(){
        when(db.queryForObject(startsWith("SELECT count(*) FROM grading_jobs"),eq(Integer.class),eq(submission),eq(7L),eq("dispatching"))).thenReturn(1,0);
        saving(invocation->{saves.incrementAndGet();throw databaseFailure("40P01");});
        worker.execute(claim);
        assertThat(saves).hasValue(1);oneDispatch();
        verify(store).event(eq(submission),eq("late_result_ignored"),isNull(),any());
        verify(store,never()).event(eq(submission),eq("graded"),isNull(),any());
    }
}
