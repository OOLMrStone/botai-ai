package org.botai.back.b2b;

import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.UUID;
import org.junit.jupiter.api.*;
import org.junit.jupiter.api.extension.ExtendWith;
import org.springframework.boot.test.system.CapturedOutput;
import org.springframework.boot.test.system.OutputCaptureExtension;
import org.springframework.core.io.ClassPathResource;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.springframework.jdbc.datasource.init.ResourceDatabasePopulator;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.postgresql.PostgreSQLContainer;
import static org.assertj.core.api.Assertions.*;

@Testcontainers
class GradingResponseReceiptsDatabaseTest {
    @Container static PostgreSQLContainer postgres = new PostgreSQLContainer("postgres:17");
    static JdbcTemplate db;
    GradingResponseReceipts receipts;

    @BeforeAll static void schema() {
        var source = new DriverManagerDataSource(postgres.getJdbcUrl(), postgres.getUsername(), postgres.getPassword());
        db = new JdbcTemplate(source);
        db.execute("CREATE TABLE grading_submissions (id uuid PRIMARY KEY)");
        new ResourceDatabasePopulator(new ClassPathResource("db/migration/V22__private_grading_response_receipts.sql")).execute(source);
    }

    @BeforeEach void setup() {
        db.execute("TRUNCATE grading_submissions CASCADE");
        receipts = new GradingResponseReceipts(db);
    }

    UUID submission() {
        UUID id = UUID.randomUUID();
        db.update("INSERT INTO grading_submissions(id) VALUES (?)", id);
        return id;
    }

    @Test void exactInvalidBodyIsPrivateAndFirstReceiptCannotBeOverwritten() {
        UUID run = UUID.randomUUID(), submission = submission();
        String raw = " \t\r\n{PRIVATE_UNVALIDATED_RESPONSE 𝑥}\n";
        assertThat(receipts.capture(run, submission, 502, raw)).isTrue();
        var expires = db.queryForObject("SELECT expires_at FROM grading_response_receipts WHERE run_id=?", java.sql.Timestamp.class, run);
        receipts.capture(run, submission, 200, "CHANGED");
        assertThat(db.queryForObject("SELECT response_body FROM grading_response_receipts WHERE run_id=? AND submission_id=?", byte[].class, run, submission)).isEqualTo(raw.getBytes(StandardCharsets.UTF_8));
        assertThat(db.queryForObject("SELECT http_status FROM grading_response_receipts WHERE run_id=?", Integer.class, run)).isEqualTo(502);
        assertThat(db.queryForObject("SELECT expires_at FROM grading_response_receipts WHERE run_id=?", java.sql.Timestamp.class, run)).isEqualTo(expires);
        assertThat(db.queryForObject("SELECT extract(epoch FROM expires_at-created_at)::int FROM grading_response_receipts WHERE run_id=?", Integer.class, run)).isEqualTo(1800);
        assertThat(expires.toInstant()).isAfter(Instant.now()).isBefore(Instant.now().plusSeconds(1801));
    }

    @Test void cleanupRemovesExpiredBodiesAndDeletingSubmissionCascades() {
        UUID expired = UUID.randomUUID(), current = UUID.randomUUID(), submission = submission();
        receipts.capture(expired, submission, 200, "OLD"); receipts.capture(current, submission, 200, "CURRENT");
        db.update("UPDATE grading_response_receipts SET created_at=now()-interval '31 minutes', expires_at=now()-interval '1 minute' WHERE run_id=?", expired);
        receipts.cleanupExpired();
        assertThat(db.queryForList("SELECT run_id FROM grading_response_receipts", UUID.class)).containsExactly(current);
        db.update("DELETE FROM grading_submissions WHERE id=?", submission);
        assertThat(db.queryForObject("SELECT count(*) FROM grading_response_receipts", Integer.class)).isZero();
    }

    @Test void databaseAlsoEnforcesByteAndRetentionBounds() {
        UUID submission = submission();
        assertThat(receipts.capture(UUID.randomUUID(), submission, 200, "x".repeat(1048576))).isTrue();
        assertThatThrownBy(() -> db.update("INSERT INTO grading_response_receipts(run_id,submission_id,http_status,response_body) VALUES (?,?,200,?)", UUID.randomUUID(), submission, new byte[1048577])).isInstanceOf(org.springframework.dao.DataIntegrityViolationException.class);
        assertThatThrownBy(() -> db.update("UPDATE grading_response_receipts SET expires_at=created_at+interval '31 minutes'")).isInstanceOf(org.springframework.dao.DataIntegrityViolationException.class);
    }

    @Test @ExtendWith(OutputCaptureExtension.class)
    void lockedReceiptTableCannotStallCaptureOrCleanup(CapturedOutput output) throws Exception {
        UUID run = UUID.randomUUID(), submission = submission();
        try (var lock = db.getDataSource().getConnection()) {
            lock.setAutoCommit(false);
            lock.createStatement().execute("LOCK TABLE grading_response_receipts IN ACCESS EXCLUSIVE MODE");
            // Test-side watchdog prevents an absent production timeout from hanging the suite.
            var watchdog = java.util.concurrent.Executors.newSingleThreadScheduledExecutor();
            var released = watchdog.schedule(() -> { try { lock.rollback(); } catch (Exception ignored) { } }, 5, java.util.concurrent.TimeUnit.SECONDS);
            try {
                long started = System.nanoTime();
                assertThat(receipts.capture(run, submission, 200, "PRIVATE_LOCKED_BODY")).isFalse();
                assertThat(java.time.Duration.ofNanos(System.nanoTime()-started)).isLessThan(java.time.Duration.ofSeconds(3));
                started = System.nanoTime();
                assertThatCode(receipts::cleanupExpired).doesNotThrowAnyException();
                assertThat(java.time.Duration.ofNanos(System.nanoTime()-started)).isLessThan(java.time.Duration.ofSeconds(3));
            } finally {
                released.cancel(false); watchdog.shutdownNow(); lock.rollback();
            }
        }
        assertThat(output.getAll()).contains("receipt_store_failed", "receipt_cleanup_failed")
            .doesNotContain("PRIVATE_LOCKED_BODY", "ERROR:", "PSQLException", "INSERT INTO", "DELETE FROM");
        assertThat(db.queryForObject("SELECT count(*) FROM grading_response_receipts WHERE run_id=?", Integer.class, run)).isZero();
    }
}
