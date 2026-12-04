package org.botai.back.b2b;

import java.util.Set;
import org.botai.back.common.ApiException;
import org.botai.back.expert.ExpertGradingBasis;
import org.botai.back.expert.ExpertReviewDocument;
import org.botai.back.grading.port.GradingGateway;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.node.ObjectNode;
import static org.assertj.core.api.Assertions.*;
import static org.botai.back.b2b.B2bAiResponseValidatorTest.*;

class B2bV3AnswerContractTest {
    final ExpertReviewDocument canonical = new ExpertReviewDocument(JSON);
    final B2bAiResponseValidator validator = new B2bAiResponseValidator(JSON, canonical);

    ObjectNode projected(ObjectNode wire) {
        var parsed = validator.parseV3(new GradingGateway.Response(JSON.write(wire), "mock", "pin", null),
            TASK, IMAGES, "pin", "mock", false);
        return (ObjectNode) JSON.read(JSON.write(parsed.document()));
    }

    @Test void standaloneAnswerIsPreservedWithoutInventingAnAssessmentOrStep() {
        var wire = B2bV3ResponseValidatorTest.bodyV3();
        ((ObjectNode) wire.get("solution")).put("answer", "STANDALONE_ANSWER $\\cancel{\\pi}^{1}$");
        var original = wire.deepCopy();
        var document = projected(wire);
        assertThat(document.at("/ocr/answer")).isEqualTo(wire.at("/solution/answer"));
        assertThat(document.at("/ocr/blocks")).hasSize(2);
        assertThat(document.at("/analysis/student_answer").isNull()).isTrue();
        assertThat(wire).isEqualTo(original);
        document.put("origin", "expert");
        canonical.validate(document, IMAGES.stream().map(i -> i.id().toString()).toList(), 2, true, Set.of());
        var basis = new ExpertGradingBasis(JSON);
        String before = basis.hash(document);
        ((ObjectNode) document.get("ocr")).put("answer", "Different answer");
        assertThat(basis.hash(document)).isNotEqualTo(before);
    }

    @Test void absentAndNullAnswersRemainCompatibleWithExistingCanonicalDocuments() {
        var wire = B2bV3ResponseValidatorTest.bodyV3();
        ((ObjectNode) wire.get("solution")).putNull("answer");
        var document = projected(wire);
        assertThat(document.at("/ocr/answer").isNull()).isTrue();
        document.put("origin", "expert");
        var images = IMAGES.stream().map(i -> i.id().toString()).toList();
        canonical.validate(document, images, 2, true, Set.of());
        ((ObjectNode) document.get("ocr")).remove("answer");
        canonical.validate(document, images, 2, true, Set.of());
    }

    @Test void optionalAnswerIsBoundedAndDoesNotOpenTheCanonicalObjectToOtherFields() {
        var document = projected(B2bV3ResponseValidatorTest.bodyV3());
        document.put("origin", "expert");
        var ocr = (ObjectNode) document.get("ocr");
        var images = IMAGES.stream().map(i -> i.id().toString()).toList();
        ocr.put("answer", "𝑥".repeat(16000));
        canonical.validate(document, images, 2, true, Set.of());
        for (String answer : java.util.List.of("", " ", "x".repeat(16001), "𝑥".repeat(16001))) {
            ocr.put("answer", answer);
            assertThatThrownBy(() -> canonical.validate(document, images, 2, true, Set.of())).isInstanceOf(ApiException.class);
        }
        ocr.put("answer", 1);
        assertThatThrownBy(() -> canonical.validate(document, images, 2, true, Set.of())).isInstanceOf(ApiException.class);
        ocr.put("answer", "x"); ocr.put("unexpected", true);
        assertThatThrownBy(() -> canonical.validate(document, images, 2, true, Set.of())).isInstanceOf(ApiException.class);
    }
}
