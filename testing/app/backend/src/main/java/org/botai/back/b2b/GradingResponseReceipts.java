package org.botai.back.b2b;

import java.nio.charset.StandardCharsets;
import java.util.UUID;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.ConnectionCallback;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

/** Private, short-lived HTTP body receipts. Never a result, public artifact or retry source. */
@Component
public class GradingResponseReceipts {
    private static final Logger LOG = LoggerFactory.getLogger(GradingResponseReceipts.class);
    private static final int MAX_BYTES = 1048576;
    private static final int QUERY_TIMEOUT_SECONDS = 1;
    private final JdbcTemplate db;

    public GradingResponseReceipts(JdbcTemplate db) { this.db = db; }

    /** The gateway has already enforced bounded strict UTF-8 decoding; keep every byte. */
    public boolean capture(UUID run, UUID submission, int status, String body) {
        if (run == null || submission == null || body == null || status < 100 || status > 599) return false;
        byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
        if (bytes.length > MAX_BYTES) {
            LOG.warn("AI diagnostic receipt skipped run_id={} reason=receipt_body_limit", run);
            return false;
        }
        try {
            db.execute((ConnectionCallback<Integer>) connection -> {
                try (var statement = connection.prepareStatement("""
                    INSERT INTO grading_response_receipts(run_id,submission_id,http_status,response_body)
                    VALUES (?,?,?,?) ON CONFLICT (run_id,submission_id) DO NOTHING
                    """)) {
                    statement.setQueryTimeout(QUERY_TIMEOUT_SECONDS);
                    statement.setObject(1, run); statement.setObject(2, submission);
                    statement.setInt(3, status); statement.setBytes(4, bytes);
                    return statement.executeUpdate();
                }
            });
            return true;
        } catch (RuntimeException error) {
            // SQL/driver exception messages can contain response data; never log the exception.
            LOG.warn("AI diagnostic receipt skipped run_id={} reason=receipt_store_failed", run);
            return false;
        }
    }

    @Scheduled(fixedDelay = 60000)
    public void cleanupExpired() {
        try {
            db.execute((ConnectionCallback<Integer>) connection -> {
                try (var statement = connection.prepareStatement("DELETE FROM grading_response_receipts WHERE expires_at<=clock_timestamp()")) {
                    statement.setQueryTimeout(QUERY_TIMEOUT_SECONDS);
                    return statement.executeUpdate();
                }
            });
        } catch (RuntimeException error) {
            LOG.warn("AI diagnostic receipt cleanup unavailable reason=receipt_cleanup_failed");
        }
    }
}
