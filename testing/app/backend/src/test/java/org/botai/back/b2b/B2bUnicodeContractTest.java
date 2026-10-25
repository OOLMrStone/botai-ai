package org.botai.back.b2b;

import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import org.botai.back.common.ApiException;
import org.botai.back.expert.ExpertReviewDocument;
import org.botai.back.grading.port.GradingGateway;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import tools.jackson.databind.node.ArrayNode;
import tools.jackson.databind.node.ObjectNode;
import static org.assertj.core.api.Assertions.*;
import static org.botai.back.b2b.B2bAiResponseValidatorTest.*;
import static org.botai.back.b2b.B2bV3ResponseValidatorTest.bodyV3;

/** Python contracts count Unicode code points, including supplementary math symbols. */
class B2bUnicodeContractTest {
    private final ExpertReviewDocument canonical = new ExpertReviewDocument(JSON);
    private final B2bAiResponseValidator validator = new B2bAiResponseValidator(JSON, canonical);

    private B2bAiResponseValidator.Parsed parse(ObjectNode root) {
        String raw = JSON.write(root);
        var response = new GradingGateway.Response(raw, "mock", "pin", null);
        var parsed = validator.parseV3(response, TASK, IMAGES, "pin", "mock", false);
        assertThat(response.exactJson()).isEqualTo(raw);
        return parsed;
    }

    @ParameterizedTest @ValueSource(strings = {"x", "𝑥"})
    void textBoundsCountCodePointsWithoutChangingTheText(String symbol) {
        for (String field : List.of("title", "line", "explanation", "answer")) {
            int limit = field.equals("title") ? 500 : 16000;
            var root = bodyV3();
            String accepted = symbol.repeat(limit);
            setText(root, field, accepted);
            var before = root.deepCopy();
            var parsed = parse(root);
            assertThat(root).isEqualTo(before);
            var document = JSON.read(JSON.write(parsed.document()));
            if (field.equals("title")) assertThat(document.at("/ocr/blocks/0/title").asText()).isEqualTo(accepted);
            if (field.equals("line")) assertThat(document.at("/ocr/blocks/0/content/lines/0").asText()).isEqualTo(accepted);
            if (field.equals("explanation")) assertThat(document.at("/analysis/block_reviews/0/explanation").asText()).isEqualTo(accepted);
            setText(root, field, accepted + symbol);
            assertThatThrownBy(() -> parse(root)).as(field).isInstanceOf(ApiException.class);
        }
    }

    private static void setText(ObjectNode root, String field, String value) {
        switch (field) {
            case "title" -> ((ObjectNode) root.at("/solution/steps/0")).put("title", value);
            case "line" -> ((ArrayNode) root.at("/solution/steps/0/lines")).set(0, JSON.read(JSON.write(value)));
            case "explanation" -> ((ObjectNode) root.at("/solution/steps/0/analysis")).put("explanation", value);
            case "answer" -> ((ObjectNode) root.get("solution")).put("answer", value);
            default -> throw new AssertionError(field);
        }
    }

    @ParameterizedTest @ValueSource(strings = {"x", "𝑥"})
    void symbolicFigureBoundsUseTheSameCharacterUnit(String symbol) {
        for (String field : List.of("variable", "note", "id", "value")) {
            int limit = switch (field) { case "variable" -> 64; case "note" -> 2000; case "id" -> 128; default -> 500; };
            var root = bodyV3();
            var figure = (ObjectNode) JSON.read("""
                {"kind":"number_line","variable":"x","note":null,
                 "points":[{"id":"p1","value":"0","included":true,"sign":null}],
                 "arcs":[{"from":"p1","to":"+inf","sign":null,"selected":true}]}
                """);
            ((ObjectNode) root.at("/solution/steps/0")).set("figure", figure);
            String accepted = symbol.repeat(limit);
            setFigureText(figure, field, accepted);
            var before = figure.deepCopy();
            var document = JSON.read(JSON.write(parse(root).document()));
            var projected = (ObjectNode) document.at("/ocr/blocks/0/content/diagram").deepCopy();
            projected.put("kind", "number_line"); projected.remove("type");
            assertThat(projected).isEqualTo(before);
            setFigureText(figure, field, accepted + symbol);
            assertThatThrownBy(() -> parse(root)).as(field).isInstanceOf(ApiException.class);
        }
    }

    private static void setFigureText(ObjectNode figure, String field, String value) {
        if (field.equals("variable") || field.equals("note")) figure.put(field, value);
        else ((ObjectNode) figure.at("/points/0")).put(field, value);
        if (field.equals("id")) ((ObjectNode) figure.at("/arcs/0")).put("from", value);
    }

    @ParameterizedTest @ValueSource(strings = {"x", "𝑥"})
    void imageAltUsesTheSameCharacterUnit(String symbol) {
        var root = bodyV3();
        UUID artifactId = UUID.randomUUID();
        ((ArrayNode) root.get("artifacts")).add(JSON.read(JSON.write(Map.of(
            "id", artifactId, "kind", "diagram", "source_image_id", IMAGES.getFirst().id(),
            "bbox", Map.of("x", 0.0, "y", 0.0, "width", 1.0, "height", 1.0),
            "media_type", "image/jpeg", "byte_size", 100, "width", 32, "height", 32, "sha256", "a".repeat(64)))));
        var figure = (ObjectNode) JSON.read(JSON.write(Map.of("kind", "image", "artifact_id", artifactId, "alt", symbol.repeat(200))));
        ((ObjectNode) root.at("/solution/steps/0")).set("figure", figure);
        var document = JSON.read(JSON.write(parse(root).document()));
        assertThat(document.at("/ocr/blocks/0/content/image/alt").asText()).isEqualTo(symbol.repeat(200));
        figure.put("alt", symbol.repeat(201));
        assertThatThrownBy(() -> parse(root)).isInstanceOf(ApiException.class);
    }

    @ParameterizedTest @ValueSource(strings = {"x", "𝑥"})
    void canonicalExpertTextRetainsItsExistingBoundInCodePoints(String symbol) {
        var document = (ObjectNode) JSON.read(JSON.write(parse(bodyV3()).document()));
        var review = (ObjectNode) document.at("/analysis/block_reviews/0");
        review.put("explanation", symbol.repeat(200000));
        var imageIds = IMAGES.stream().map(image -> image.id().toString()).toList();
        canonical.validateAi(document, imageIds, TASK.maxScore(), Set.of());
        review.put("explanation", symbol.repeat(200001));
        assertThatThrownBy(() -> canonical.validateAi(document, imageIds, TASK.maxScore(), Set.of())).isInstanceOf(ApiException.class);
    }
}
