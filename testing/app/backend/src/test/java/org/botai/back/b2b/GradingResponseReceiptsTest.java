package org.botai.back.b2b;

import java.nio.charset.StandardCharsets;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.springframework.boot.test.system.CapturedOutput;
import org.springframework.boot.test.system.OutputCaptureExtension;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.ConnectionCallback;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.Mockito.*;
import static org.mockito.AdditionalMatchers.aryEq;

@ExtendWith(OutputCaptureExtension.class)
class GradingResponseReceiptsTest {
    @Test void storesExactUtf8BytesWithoutParsingOrLoggingTheBody(CapturedOutput output) throws Exception {
        var db = mock(JdbcTemplate.class);
        var receipts = new GradingResponseReceipts(db);
        UUID run = UUID.randomUUID(), submission = UUID.randomUUID();
        String raw = " \t\r\n{invalid PRIVATE_RECEIPT_TEXT 𝑥}\n ";
        var connection = mock(java.sql.Connection.class);
        var statement = mock(java.sql.PreparedStatement.class);
        when(connection.prepareStatement(anyString())).thenReturn(statement);
        when(db.execute(any(ConnectionCallback.class))).thenAnswer(call -> ((ConnectionCallback<?>)call.getArgument(0)).doInConnection(connection));
        assertThat(receipts.capture(run, submission, 200, raw)).isTrue();
        verify(connection).prepareStatement(contains("ON CONFLICT"));
        verify(statement).setObject(1, run); verify(statement).setObject(2, submission);
        verify(statement).setInt(3, 200); verify(statement).setBytes(eq(4), aryEq(raw.getBytes(StandardCharsets.UTF_8)));
        receipts.cleanupExpired();
        verify(statement, times(2)).setQueryTimeout(1); verify(statement, times(2)).close();
        verify(db, never()).setQueryTimeout(anyInt());
        assertThat(output.getAll()).doesNotContain("PRIVATE_RECEIPT_TEXT", raw);
    }

    @Test void limitIsUtf8BytesAndOversizedBodiesAreNotTruncated() {
        var db = mock(JdbcTemplate.class);
        var receipts = new GradingResponseReceipts(db);
        when(db.execute(any(ConnectionCallback.class))).thenReturn(1);
        assertThat(receipts.capture(UUID.randomUUID(), UUID.randomUUID(), 200, "𝑥".repeat(262144))).isTrue();
        clearInvocations(db);
        assertThat(receipts.capture(UUID.randomUUID(), UUID.randomUUID(), 200, "𝑥".repeat(262145))).isFalse();
        verifyNoInteractions(db);
    }

    @Test void databaseFailuresAreBestEffortAndCannotLeakSqlOrResponse(CapturedOutput output) {
        var db = mock(JdbcTemplate.class);
        var receipts = new GradingResponseReceipts(db);
        UUID run = UUID.randomUUID();
        when(db.execute(any(ConnectionCallback.class))).thenThrow(new IllegalStateException("SECRET_SQL PRIVATE_BODY private-test-token"));
        assertThat(receipts.capture(run, UUID.randomUUID(), 502, "PRIVATE_BODY")).isFalse();
        assertThatCode(receipts::cleanupExpired).doesNotThrowAnyException();
        assertThat(output.getAll()).contains(run.toString(), "receipt_store_failed", "receipt_cleanup_failed")
            .doesNotContain("SECRET_SQL", "PRIVATE_BODY", "private-test-token", "IllegalStateException");
    }
}
