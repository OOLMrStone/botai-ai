package org.botai.back.b2b;

import com.sun.net.httpserver.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.concurrent.atomic.*;
import org.botai.back.common.*;
import org.botai.back.expert.ExpertReviewDocument;
import org.botai.back.grading.SubmissionStore;
import org.botai.back.media.SubmissionArtifactService;
import org.botai.back.media.port.ObjectStorage;
import org.junit.jupiter.api.*;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.transaction.support.*;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.Mockito.*;

class HttpB2bGradingGatewayTest {
 HttpServer server;HttpB2bGradingGateway gateway;AtomicInteger posts;AtomicReference<String> mode;AtomicInteger headerVariant;String raw;
 @BeforeEach void setup()throws Exception{server=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);server.setExecutor(java.util.concurrent.Executors.newVirtualThreadPerTaskExecutor());server.start();posts=new AtomicInteger();mode=new AtomicReference<>("mock");headerVariant=new AtomicInteger();raw=B2bAiResponseValidatorTest.JSON.write(B2bV3ResponseValidatorTest.bodyV3());var store=mock(SubmissionStore.class);var db=mock(JdbcTemplate.class);when(store.db()).thenReturn(db);when(db.queryForObject(anyString(),eq(Boolean.class),any(Object[].class))).thenReturn(false);when(db.queryForObject(anyString(),eq(Integer.class),any(Object[].class))).thenReturn(1);var json=B2bAiResponseValidatorTest.JSON;gateway=new HttpB2bGradingGateway("http://127.0.0.1:"+server.getAddress().getPort(),"private-test",json,new B2bConfig(true,false,""),store,mock(ObjectStorage.class),mock(SubmissionArtifactService.class),new ExpertReviewDocument(json));var origins=mock(SubmissionOrigins.class);when(origins.valid(any(),anyBoolean())).thenReturn(true);ReflectionTestUtils.setField(gateway,"origins",origins);TransactionTemplate tx=mock(TransactionTemplate.class);doAnswer(i->{((java.util.function.Consumer<org.springframework.transaction.TransactionStatus>)i.getArgument(0)).accept(mock(org.springframework.transaction.TransactionStatus.class));return null;}).when(tx).executeWithoutResult(any());ReflectionTestUtils.setField(gateway,"transactions",tx);server.createContext("/internal/v3/grading/capabilities",e->{assertThat(e.getRequestHeaders().getFirst("Authorization")).isEqualTo("Bearer private-test");send(e,capabilities(mode.get()));});server.createContext("/internal/v3/grading",e->{posts.incrementAndGet();String body=new String(e.getRequestBody().readAllBytes(),StandardCharsets.UTF_8);assertThat(body).contains("photo-grade.v3","name=\"solution_images\"",B2bAiResponseValidatorTest.TASK.referenceAnswer()).doesNotContain("Cookie","object_key");if(headerVariant.get()!=1)e.getResponseHeaders().set("X-Request-ID",e.getRequestHeaders().getFirst("X-Request-ID"));if(headerVariant.get()==2)e.getResponseHeaders().add("X-Request-ID",UUID.randomUUID().toString());e.getResponseHeaders().set("X-Grading-Contract-Version","photo-grade.v3");e.getResponseHeaders().set("X-Grading-Provider-Mode","mock");e.getResponseHeaders().set("X-Grading-Package-Id",headerVariant.get()==3?"wrong":"pin");send(e,raw);});}
 @AfterEach void close(){gateway.stopObservers();server.stop(0);}
 static String capabilities(String mode){var result=new LinkedHashMap<String,Object>();result.put("contract_version","photo-grade.v3");result.put("provider_mode",mode);result.put("deadline_seconds",360);result.put("input_modes",List.of("prepared","from-images"));result.put("live_calls_allowed",false);result.put("grade_analysis",Map.of("path","/internal/v3/grading/grade-analysis","contract_version","expert-grading.v1"));result.put("max_solution_images",4);result.put("max_image_bytes",8388608);result.put("artifact_ttl_seconds",1800);result.put("max_diagram_artifacts",8);result.put("max_artifact_bytes",1048576);List<Object> tasks=new ArrayList<>();int[] maxima={2,3,2,2,3,4,4};for(int n=14;n<=20;n++)tasks.add(Map.of("task_number",n,"max_score",maxima[n-14],"supported",true,"package_available",true,"package_id","pin","response_contract","photo-grade.v3"));result.put("tasks",tasks);return B2bAiResponseValidatorTest.JSON.write(result);}
 static void send(HttpExchange e,String body)throws java.io.IOException{byte[] bytes=body.getBytes(StandardCharsets.UTF_8);e.getResponseHeaders().set("Content-Type","application/json");e.sendResponseHeaders(200,bytes.length);e.getResponseBody().write(bytes);e.close();}
 B2bGradingGateway.Validated grade(){return gateway.grade(UUID.randomUUID(),UUID.randomUUID(),1,B2bAiResponseValidatorTest.TASK,B2bAiResponseValidatorTest.IMAGES,"pin","mock");}
 @Test void navigationIsRunScopedOptionalAndOutsideTheGrade(){
  var json=B2bAiResponseValidatorTest.JSON;
  var baseline=json.read(json.write(grade().result().feedback()));
  var run=UUID.randomUUID();
  var artifact=UUID.randomUUID();
  var image=B2bAiResponseValidatorTest.IMAGES.getFirst().id().toString();
  String region="""
    {"page":1,"bbox":[100,20,900,320],"kind":"text"}
    """;
  String valid="""
    {"solution_image_ids":["%s"],"navigation":[[%s],[]]}
    """.formatted(image,region);
  var payload=new AtomicReference<>(valid);
  var cancel=new AtomicReference<Thread>();
  var gets=new AtomicInteger();
  server.createContext("/internal/v3/grading/runs/"+run+"/artifacts/"+artifact,e->{
   assertThat(e.getRequestMethod()).isEqualTo("GET");
   assertThat(e.getRequestHeaders().getFirst("Authorization")).isEqualTo("Bearer private-test");
   gets.incrementAndGet();
   var caller=cancel.get();
   if(caller!=null){caller.interrupt();e.close();return;}
   if(payload.get()==null){e.sendResponseHeaders(404,-1);e.close();}else send(e,payload.get());
  });
  server.removeContext("/internal/v3/grading");
  server.createContext("/internal/v3/grading",e->{
   posts.incrementAndGet();
   e.getRequestBody().readAllBytes();
   var h=e.getResponseHeaders();
   h.set("X-Request-ID",run.toString());
   h.set("X-Grading-Contract-Version","photo-grade.v3");
   h.set("X-Grading-Provider-Mode","mock");
   h.set("X-Grading-Package-Id","pin");
   h.set("X-Navigation-Artifact-Id",artifact.toString());
   send(e,raw);
  });
  java.util.function.Supplier<B2bGradingGateway.Validated> fetch=()->gateway.grade(run,UUID.randomUUID(),1,
      B2bAiResponseValidatorTest.TASK,B2bAiResponseValidatorTest.IMAGES,"pin","mock");
  var result=fetch.get();
  assertThat(result.raw().exactJson()).isEqualTo(raw);
  var doc=(tools.jackson.databind.node.ObjectNode)json.read(json.write(result.result().feedback()));
  var source=doc.at("/ocr/blocks/0/sources/0");
  assertThat(source.path("image_id").asText()).isEqualTo(image);
  assertThat(source.path("kind").asText()).isEqualTo("text");
  assertThat(source.path("automatic").asBoolean()).isTrue();
  assertThat(source.path("bbox")).isEqualTo(json.read("""
    {"x":0.1,"y":0.02,"width":0.8,"height":0.3}
    """));
  assertThat(doc.at("/ocr/blocks/1/sources")).isEmpty();
  var basis=new org.botai.back.expert.ExpertGradingBasis(json);
  assertThat(basis.hash(doc)).isEqualTo(basis.hash(baseline));
  doc.put("origin","expert");
  ((tools.jackson.databind.node.ObjectNode)doc.at("/ocr/blocks/0")).put("title","Правка");
  new ExpertReviewDocument(json).validate(doc,List.of(image),2,true);
  assertThat(basis.hash(doc)).isNotEqualTo(basis.hash(baseline));
  for(String invalid:Arrays.asList(valid.replace(image,UUID.randomUUID().toString()),
      valid.replace(",[]",""),valid.replace(",[]",",["+region.replace("900","99")+"]"),
      valid.replace("100,20","100.5,20"),valid.replace("900","1001"),valid.replace("text","unknown"),
      valid.replace("1,","2,"),valid.replace(region,String.join(",",Collections.nCopies(33,region))),
      valid+"{}",null)){
   payload.set(invalid);
   assertThat(json.read(json.write(fetch.get().result().feedback()))).isEqualTo(baseline);
  }
  cancel.set(Thread.currentThread());
  try {
   var interrupted=fetch.get();
   assertThat(Thread.interrupted()).isTrue();
   assertThat(json.read(json.write(interrupted.result().feedback()))).isEqualTo(baseline);
  } finally {Thread.interrupted();}
  assertThat(posts.get()).isEqualTo(gets.get()+1);
 }
 @Test void exactAuthenticatedBoundaryPreservesRawAndCanonical(){var result=grade();assertThat(result.raw().exactJson()).isEqualTo(raw);assertThat(result.result().feedback()).containsEntry("schema_version","expert-review.v2");assertThat(posts).hasValue(1);}
 @Test void whitespaceFromTheV3HttpResponseSurvivesValidationAndProjection(){raw="\n \t"+raw+"\r\n";var result=grade();assertThat(result.raw().exactJson()).isEqualTo(raw);assertThat(result.result().graded()).isTrue();assertThat(result.result().feedback()).containsEntry("schema_version","expert-review.v2");assertThat(posts).hasValue(1);}
 @Test @org.junit.jupiter.api.extension.ExtendWith(org.springframework.boot.test.system.OutputCaptureExtension.class)
 void invalidResponseLogsOnlyTheBoundaryAndRunId(org.springframework.boot.test.system.CapturedOutput output){
  raw="{PRIVATE_MODEL_RESPONSE}";UUID run=UUID.randomUUID();
  assertThatThrownBy(()->gateway.grade(run,UUID.randomUUID(),1,B2bAiResponseValidatorTest.TASK,B2bAiResponseValidatorTest.IMAGES,"pin","mock")).extracting("code").isEqualTo("invalid_ai_response");
  assertThat(output.getAll()).contains("run_id="+run,"boundary=json_syntax").doesNotContain("PRIVATE_MODEL_RESPONSE","private-test");
  assertThat(posts).hasValue(1);
 }
 @Test void preparedMetadataPreservesRequiredNullWithProductionNonNullCodec()throws Exception{
  var nonNull=tools.jackson.databind.json.JsonMapper.builder().changeDefaultPropertyInclusion(v->v.withValueInclusion(com.fasterxml.jackson.annotation.JsonInclude.Include.NON_NULL).withContentInclusion(com.fasterxml.jackson.annotation.JsonInclude.Include.NON_NULL)).build();
  ReflectionTestUtils.setField(gateway,"json",new JsonCodec(nonNull));
  var metadata=new AtomicReference<String>();
  server.removeContext("/internal/v3/grading");
  server.createContext("/internal/v3/grading",e->{posts.incrementAndGet();String body=new String(e.getRequestBody().readAllBytes(),StandardCharsets.UTF_8);int start=body.indexOf("\r\n\r\n")+4;metadata.set(body.substring(start,body.indexOf("\r\n--",start)));e.getResponseHeaders().set("X-Request-ID",e.getRequestHeaders().getFirst("X-Request-ID"));e.getResponseHeaders().set("X-Grading-Contract-Version","photo-grade.v3");e.getResponseHeaders().set("X-Grading-Provider-Mode","mock");e.getResponseHeaders().set("X-Grading-Package-Id","pin");send(e,raw);});
  grade();var sent=B2bAiResponseValidatorTest.JSON.read(metadata.get());
  assertThat(sent.propertyNames()).containsExactlyInAnyOrder("contract_version","task_version_id","task","solution_image_ids");
  assertThat(sent.path("task").propertyNames()).containsExactlyInAnyOrder("id","task_number","max_score","statement","reference_answer","reference_solution");
  assertThat(sent.path("task").has("reference_solution")).isTrue();assertThat(sent.path("task").get("reference_solution").isNull()).isTrue();assertThat(posts).hasValue(1);
 }
 @Test void missingDuplicateAndMismatchedHeadersFailClosed(){for(int variant=1;variant<=3;variant++){headerVariant.set(variant);assertThatThrownBy(this::grade).extracting("code").isEqualTo("invalid_ai_headers");}assertThat(posts).hasValue(3);}
 @Test void freshCapabilitiesBlockLiveDriftBeforeAnyPaidPost(){assertThat(gateway.capabilities().get(16).providerMode()).isEqualTo("mock");mode.set("live");assertThatThrownBy(this::grade).extracting("code").isEqualTo("grading_unavailable");assertThat(posts).hasValue(0);}
 @Test void manualReferenceIsASeparatePartAndUsesBoundMetadata(){var store=(SubmissionStore)ReflectionTestUtils.getField(gateway,"store");var db=store.db();byte[] reference={8,7,6};UUID input=B2bAiResponseValidatorTest.TASK.id();var origins=(SubmissionOrigins)ReflectionTestUtils.getField(gateway,"origins");when(origins.requiresImagePreparation(any())).thenReturn(true);when(origins.referenceImage(any())).thenReturn(Map.of("id",input,"object_key","private-reference","sha256",org.botai.back.media.PdfLimits.hash(reference)));ObjectStorage storage=(ObjectStorage)ReflectionTestUtils.getField(gateway,"storage");when(storage.get("private-reference",8388608)).thenReturn(reference);server.createContext("/internal/v3/grading/from-images",e->{String body=new String(e.getRequestBody().readAllBytes(),StandardCharsets.UTF_8);assertThat(body).contains("name=\"task_image\"","name=\"solution_images\"","\"task_image_id\":\""+input+"\"","\"task_id\":\""+input+"\"","\"task_number\":16").doesNotContain(B2bAiResponseValidatorTest.TASK.referenceAnswer(),"\"task\":");e.getResponseHeaders().set("X-Request-ID",e.getRequestHeaders().getFirst("X-Request-ID"));e.getResponseHeaders().set("X-Grading-Contract-Version","photo-grade.v3");e.getResponseHeaders().set("X-Grading-Provider-Mode","mock");e.getResponseHeaders().set("X-Grading-Package-Id","pin");send(e,raw);});assertThat(grade().task().id()).isEqualTo(input);}
 @Test void capabilitiesAreExactAndHonorAiLiveCallsGate(){assertThat(gateway.capabilities()).hasSize(7);assertThat(gateway.gradeAnalysisAvailable()).isTrue();mode.set("live");assertThat(gateway.capabilities()).isEmpty();assertThat(gateway.gradeAnalysisAvailable()).isFalse();server.removeContext("/internal/v3/grading/capabilities");server.createContext("/internal/v3/grading/capabilities",e->send(e,capabilities("mock").replace("{","{\"unexpected\":true,")));assertThat(gateway.capabilities()).isEmpty();}
 String actualCapabilities()throws Exception{try(var stream=getClass().getResourceAsStream("/b2b/ai-capabilities-captured-20261016.json")){byte[] bytes=Objects.requireNonNull(stream).readAllBytes();assertThat(org.botai.back.media.PdfLimits.hash(bytes)).isEqualTo("b561018af4b6046eb06c2f3dd16b247de4b26e15df0d6130e92f91bc873c43b7");return new String(bytes,StandardCharsets.UTF_8).replace("/internal/v2/","/internal/v3/").replace("photo-grade.v2","photo-grade.v3");}}
 void serveCapabilities(String body){server.removeContext("/internal/v3/grading/capabilities");server.createContext("/internal/v3/grading/capabilities",e->send(e,body));}
 @Test void actualCapturedCapabilitiesAcceptsPythonFloatingPointDeadlineWithoutDispatch()throws Exception{String actual=actualCapabilities();assertThat(actual).contains("\"deadline_seconds\":360.0");serveCapabilities(actual);var accepted=gateway.capabilities();assertThat(accepted).containsOnlyKeys(14,15,16,17,18,19,20);assertThat(accepted.get(16).providerMode()).isEqualTo("live");assertThat(accepted.get(16).packageId()).isEqualTo("sha256:7b36d7a6fa70a5e9dc497daa1863349aac4cdd906d724980baa1a89eae3000da");assertThat(gateway.gradeAnalysisAvailable()).isTrue();gateway.requireManualAvailable();assertThat(posts).hasValue(0);}
 @Test void deadlineAcceptsIntegersAndPositiveFiniteFractionsOnly()throws Exception{String actual=actualCapabilities();for(String value:List.of("360","360.0","359.5","0.5")){serveCapabilities(actual.replace("\"deadline_seconds\":360.0","\"deadline_seconds\":"+value));assertThat(gateway.capabilities()).as("supported numeric deadline "+value).hasSize(7);assertThat(gateway.capabilityFailureCode()).isNull();}assertThat(posts).hasValue(0);}
 @Test void deadlineRejectsStringsBooleansNullNonFiniteAndOutOfRangeWithoutDispatch()throws Exception{String actual=actualCapabilities();for(String value:List.of("\"360\"","true","false","null","NaN","Infinity","-Infinity","1e309","0","-1","360.1","361")){serveCapabilities(actual.replace("\"deadline_seconds\":360.0","\"deadline_seconds\":"+value));assertThat(gateway.capabilities()).as("invalid deadline "+value).isEmpty();assertThat(gateway.gradeAnalysisAvailable()).isFalse();assertThat(gateway.capabilityFailureCode()).isIn("invalid_json","invalid_deadline_seconds");}assertThat(posts).hasValue(0);}
 @Test void acceptingFloatDeadlineDoesNotRelaxOtherStrictCapabilityFields()throws Exception{String actual=actualCapabilities();serveCapabilities(actual.replace("\"max_solution_images\":4","\"max_solution_images\":4.0"));assertThat(gateway.capabilities()).isEmpty();assertThat(gateway.capabilityFailureCode()).isEqualTo("invalid_limits");serveCapabilities(actual.replace("photo-grade.v3","private_fixture_marker"));assertThat(gateway.capabilities()).isEmpty();assertThat(gateway.capabilityFailureCode()).isEqualTo("invalid_contract");assertThat(posts).hasValue(0);}
 @Test void oversizedResponseIsUnknownAndNeverReplayed(){raw="x".repeat(1048577);assertThatThrownBy(this::grade).extracting("code").isEqualTo("unknown_after_dispatch");assertThat(posts).hasValue(1);}
 @Test void lateFinalFactsAreReconciledAfterHttpResponseWithoutInventingCompletion()throws Exception{UUID run=UUID.randomUUID(),submission=UUID.randomUUID();LocalDemoEvents events=mock(LocalDemoEvents.class);var job=new LocalDemoEvents.ObserverJob(run,submission,1);when(events.claimObservers()).thenReturn(List.of(job));when(events.observerTarget(job)).thenReturn(true);var completed=new AtomicBoolean();var firstSeen=new java.util.concurrent.CountDownLatch(1);var imported=new java.util.concurrent.atomic.AtomicReference<String>();doAnswer(call->{String page=call.getArgument(2);imported.set(page);if(page.contains("stage_completed"))completed.set(true);return false;}).when(events).importPage(eq(run),eq(submission),anyString(),anyLong());when(events.observedTerminal(run)).thenAnswer(call->completed.get());ReflectionTestUtils.setField(gateway,"events",events);server.createContext("/internal/v3/grading/runs/"+run+"/events",e->{firstSeen.countDown();send(e,completed.get()?"{}":"{\"items\":[],\"next_after\":0,\"has_more\":false}");});gateway.reconcileObservers();assertThat(firstSeen.await(1,java.util.concurrent.TimeUnit.SECONDS)).isTrue();verify(events,timeout(1000)).importPage(eq(run),eq(submission),anyString(),anyLong());verify(events,never()).finishObserver(any());gateway.grade(run,submission,1,B2bAiResponseValidatorTest.TASK,B2bAiResponseValidatorTest.IMAGES,"pin","mock");server.removeContext("/internal/v3/grading/runs/"+run+"/events");server.createContext("/internal/v3/grading/runs/"+run+"/events",e->send(e,"{\"items\":[{\"seq\":1,\"run_id\":\""+run+"\",\"type\":\"stage_completed\",\"phase\":\"validation\",\"created_at\":\"2026-10-16T12:00:00Z\",\"data\":{}},{\"seq\":2,\"run_id\":\""+run+"\",\"type\":\"completed\",\"phase\":\"validation\",\"created_at\":\"2026-10-16T12:00:00Z\",\"data\":{}}],\"next_after\":2,\"has_more\":false}"));gateway.reconcileObservers();verify(events,timeout(2000)).finishObserver(run);assertThat(imported.get()).contains("stage_completed","completed");}
 @Test void stalledObserverDoesNotDelaySuccessfulCompletionAndDrainHasOneTotalDeadline()throws Exception{UUID run=UUID.randomUUID(),submission=UUID.randomUUID();LocalDemoEvents events=mock(LocalDemoEvents.class);var job=new LocalDemoEvents.ObserverJob(run,submission,1);when(events.claimObservers()).thenReturn(List.of(job));when(events.observerTarget(job)).thenReturn(true);ReflectionTestUtils.setField(gateway,"events",events);var entered=new java.util.concurrent.CountDownLatch(1);server.createContext("/internal/v3/grading/runs",e->{entered.countDown();try{Thread.sleep(10000);}catch(InterruptedException ignored){}try{send(e,"{}");}catch(java.io.IOException ignored){}});long drainStart=System.nanoTime();gateway.reconcileObservers();assertThat(entered.await(1,java.util.concurrent.TimeUnit.SECONDS)).isTrue();long gradeStart=System.nanoTime();grade();assertThat(java.time.Duration.ofNanos(System.nanoTime()-gradeStart)).isLessThan(java.time.Duration.ofSeconds(2));var slots=(java.util.concurrent.Semaphore)ReflectionTestUtils.getField(gateway,"observerSlots");while(slots.availablePermits()!=4&&System.nanoTime()-drainStart<java.util.concurrent.TimeUnit.SECONDS.toNanos(3))Thread.sleep(10);assertThat(slots.availablePermits()).isEqualTo(4);assertThat(java.time.Duration.ofNanos(System.nanoTime()-drainStart)).isLessThan(java.time.Duration.ofMillis(3100));verify(events,never()).finishObserver(any());} @Test void multipleSlowPagesShareOneThreeSecondBudget()throws Exception{UUID run=UUID.randomUUID(),submission=UUID.randomUUID();LocalDemoEvents events=mock(LocalDemoEvents.class);var job=new LocalDemoEvents.ObserverJob(run,submission,1);when(events.claimObservers()).thenReturn(List.of(job));when(events.observerTarget(job)).thenReturn(true);when(events.importPage(eq(run),eq(submission),anyString(),anyLong())).thenReturn(true);ReflectionTestUtils.setField(gateway,"events",events);var requests=new AtomicInteger();server.createContext("/internal/v3/grading/runs/"+run+"/events",e->{requests.incrementAndGet();try{Thread.sleep(800);send(e,"{\"items\":[],\"next_after\":0,\"has_more\":true}");}catch(Exception ignored){}});long start=System.nanoTime();gateway.reconcileObservers();var slots=(java.util.concurrent.Semaphore)ReflectionTestUtils.getField(gateway,"observerSlots");while(slots.availablePermits()!=4&&System.nanoTime()-start<java.util.concurrent.TimeUnit.SECONDS.toNanos(3))Thread.sleep(10);assertThat(slots.availablePermits()).isEqualTo(4);assertThat(requests.get()).isBetween(2,3);assertThat(java.time.Duration.ofNanos(System.nanoTime()-start)).isLessThan(java.time.Duration.ofMillis(3100));verify(events,never()).finishObserver(any());}

 @Test void classifiedHttpFailureIsRecordedWithoutReplayingPaidPost()throws Exception{
  var events=mock(LocalDemoEvents.class);ReflectionTestUtils.setField(gateway,"events",events);
  server.removeContext("/internal/v3/grading");
  server.createContext("/internal/v3/grading",e->{posts.incrementAndGet();e.getResponseHeaders().set("X-Request-ID",e.getRequestHeaders().getFirst("X-Request-ID"));e.getResponseHeaders().set("X-Grading-Contract-Version","photo-grade.v3");e.getResponseHeaders().set("X-Grading-Provider-Mode","mock");e.getResponseHeaders().set("X-Grading-Package-Id","pin");byte[] body="""
   {"error":{"code":"llm_bad_response","message":"PRIVATE MODEL MESSAGE","details":{"failure_category":"model_response","diagnostic_code":602,"reason_code":"provider_output_truncated","phase":"analysis","step":"analysis","attempt":4,"max_attempts":4,"exhausted":true}}}
   """.getBytes(StandardCharsets.UTF_8);e.getResponseHeaders().set("Content-Type","application/json");e.sendResponseHeaders(502,body.length);e.getResponseBody().write(body);e.close();});
  assertThatThrownBy(this::grade).extracting("code").isEqualTo("ai_error_502");
  var details=org.mockito.ArgumentCaptor.forClass(tools.jackson.databind.JsonNode.class);verify(events).recordHttpFailure(any(),any(),details.capture());
  assertThat(details.getValue().path("diagnostic_code").asInt()).isEqualTo(602);assertThat(details.getValue().has("message")).isFalse();assertThat(posts).hasValue(1);
 }
 @Test void earlyBusyWithNoPackagePreservesClassificationWithoutReplay()throws Exception{
  var events=mock(LocalDemoEvents.class);ReflectionTestUtils.setField(gateway,"events",events);
  server.removeContext("/internal/v3/grading");
  server.createContext("/internal/v3/grading",e->{posts.incrementAndGet();e.getResponseHeaders().set("X-Request-ID",e.getRequestHeaders().getFirst("X-Request-ID"));e.getResponseHeaders().set("X-Grading-Contract-Version","photo-grade.v3");e.getResponseHeaders().set("X-Grading-Provider-Mode","mock");e.getResponseHeaders().set("X-Grading-Package-Id","none");byte[] body="""
   {"error":{"code":"llm_bad_response","message":"PRIVATE MODEL MESSAGE","details":{"failure_category":"model_response","diagnostic_code":602,"reason_code":"provider_output_truncated","phase":"analysis","step":"analysis","attempt":4,"max_attempts":4,"exhausted":true}}}
   """.getBytes(StandardCharsets.UTF_8);e.getResponseHeaders().set("Content-Type","application/json");e.sendResponseHeaders(429,body.length);e.getResponseBody().write(body);e.close();});
  assertThatThrownBy(this::grade).extracting("code").isEqualTo("ai_error_429");
  var details=org.mockito.ArgumentCaptor.forClass(tools.jackson.databind.JsonNode.class);verify(events).recordHttpFailure(any(),any(),details.capture());
  assertThat(details.getValue().path("diagnostic_code").asInt()).isEqualTo(602);assertThat(details.getValue().has("message")).isFalse();assertThat(posts).hasValue(1);
 }

 @Test void advertisedQueueLimitsAreStrictAndOlderCapabilitiesDefaultToOne(){
  var body=(tools.jackson.databind.node.ObjectNode)B2bAiResponseValidatorTest.JSON.read(capabilities("mock"));body.put("concurrency",4);body.put("available_run_records",0);serveCapabilities(B2bAiResponseValidatorTest.JSON.write(body));assertThat(gateway.capabilities()).hasSize(7);assertThat(gateway.concurrency()).isEqualTo(4);assertThat(gateway.availableRunRecords()).isZero();
  body.put("concurrency",9);serveCapabilities(B2bAiResponseValidatorTest.JSON.write(body));assertThat(gateway.capabilities()).isEmpty();
  serveCapabilities(capabilities("mock"));assertThat(gateway.capabilities()).hasSize(7);assertThat(gateway.concurrency()).isEqualTo(1);assertThat(gateway.availableRunRecords()).isEqualTo(1);assertThat(posts).hasValue(0);
 }

 @Test void diagnosticReceiptPrecedesJsonAndHeaderValidationWithoutChangingResponse(){
  var receipts=mock(GradingResponseReceipts.class);ReflectionTestUtils.setField(gateway,"receipts",receipts);
  UUID run=UUID.randomUUID(),submission=UUID.randomUUID();raw=" \t\r\n{PRIVATE_INVALID_JSON}\n";
  assertThatThrownBy(()->gateway.grade(run,submission,1,B2bAiResponseValidatorTest.TASK,B2bAiResponseValidatorTest.IMAGES,"pin","mock")).extracting("code").isEqualTo("invalid_ai_response");
  verify(receipts).capture(run,submission,200,raw);
  headerVariant.set(1);UUID nextRun=UUID.randomUUID();raw="\n"+B2bAiResponseValidatorTest.JSON.write(B2bV3ResponseValidatorTest.bodyV3())+"\t";
  assertThatThrownBy(()->gateway.grade(nextRun,submission,1,B2bAiResponseValidatorTest.TASK,B2bAiResponseValidatorTest.IMAGES,"pin","mock")).extracting("code").isEqualTo("invalid_ai_headers");
  verify(receipts).capture(nextRun,submission,200,raw);assertThat(posts).hasValue(2);
 }

 @Test @org.junit.jupiter.api.extension.ExtendWith(org.springframework.boot.test.system.OutputCaptureExtension.class)
 void unavailableDiagnosticReceiptNeverDiscardsAValidResponseOrLogsPrivateText(org.springframework.boot.test.system.CapturedOutput output){
  var receipts=mock(GradingResponseReceipts.class);ReflectionTestUtils.setField(gateway,"receipts",receipts);
  doThrow(new IllegalStateException("PRIVATE_BODY PRIVATE_SQL private-test")).when(receipts).capture(any(),any(),anyInt(),anyString());
  raw=" \n"+raw+"\r\n";var result=grade();assertThat(result.raw().exactJson()).isEqualTo(raw);assertThat(result.result().graded()).isTrue();assertThat(posts).hasValue(1);
  assertThat(output.getAll()).contains("receipt_store_failed").doesNotContain("PRIVATE_BODY","PRIVATE_SQL","private-test","IllegalStateException");
 }

}
