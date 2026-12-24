package org.botai.back.b2b;
import org.botai.back.common.ApiException;
import org.botai.back.expert.ExpertReviewDocument;
import org.botai.back.grading.port.GradingGateway;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.node.ObjectNode;
import static org.assertj.core.api.Assertions.*;
import static org.botai.back.b2b.B2bAiResponseValidatorTest.*;
class B2bV3ResponseValidatorTest {
 final B2bAiResponseValidator validator = new B2bAiResponseValidator(JSON, new ExpertReviewDocument(JSON));
 static ObjectNode bodyV3() {
  var root=body(); var solution=(ObjectNode)root.remove("ocr"); root.remove("analysis");
  for(var step:solution.path("steps")) ((ObjectNode)step).set("analysis",JSON.read(step.path("id").asText().equals("s1")?"{\"status\":\"error\",\"explanation\":\"Неверное преобразование\",\"caused_by\":[]}":"{\"status\":\"consequence\",\"explanation\":\"Следствие первого шага\",\"caused_by\":[\"s1\"]}"));
  ((ObjectNode)solution.path("steps").get(0)).set("lines",JSON.read("[\"$\\\\cancel{\\\\pi}^{1} \\\\le k$\"]"));
  root.set("solution",solution);return root;
 }
 B2bAiResponseValidator.Parsed parse(ObjectNode root){return validator.parseV3(new GradingGateway.Response(JSON.write(root),"mock","pin",null),TASK,IMAGES,"pin","mock",false);}
 @Test void acceptsJsonWhitespaceWithoutRewritingTheExactResponse(){
  String body=JSON.write(bodyV3());
  for(String padding:java.util.List.of(" ","\n","\r\n","\t"," \t\r\n")){
   String raw=padding+body+padding;
   var response=new GradingGateway.Response(raw,"mock","pin",null);
   var parsed=validator.parseV3(response,TASK,IMAGES,"pin","mock",false);
   assertThat(parsed.score()).isEqualTo(1);
   assertThat(response.exactJson()).isEqualTo(raw);
  }
 }
 @Test void jsonWhitespaceDoesNotAllowWrappersExtraDocumentsOrDuplicateKeys(){
  String body=JSON.write(bodyV3());
  for(String raw:java.util.List.of("\n"+body+" {}\n","\n```json\n"+body+"\n```\n","\n["+body+"]\n","\u00a0"+body,"\n"+body.replaceFirst("\\{","{\"is_graded\":false,")+"\n")){
   assertThatThrownBy(()->validator.parseV3(new GradingGateway.Response(raw,"mock","pin",null),TASK,IMAGES,"pin","mock",false)).isInstanceOf(ApiException.class);
  }
 }
 @Test void preservesCancellationCausalityAndScoreWithoutInventingCorrections(){
  var input=bodyV3();var before=input.deepCopy();var p=parse(input);var doc=JSON.read(JSON.write(p.document()));
  assertThat(input).isEqualTo(before);assertThat(doc.at("/ocr/blocks/0/content/lines")).isEqualTo(input.at("/solution/steps/0/lines"));
  assertThat(doc.at("/analysis/block_reviews/1/follows_from_block_ids")).isEqualTo(input.at("/solution/steps/1/analysis/caused_by"));
  assertThat(doc.at("/analysis/block_reviews/0/explanation").asText()).isEqualTo("Неверное преобразование");
  assertThat(doc.at("/analysis/findings/0/correct_version").isNull()).isTrue();assertThat(doc.at("/analysis/findings/0").has("penalty")).isFalse();assertThat(p.score()).isEqualTo(1);
 }
 @Test void uncertaintyStaysASeparateStatusAndDoesNotPropagate(){
  var root=bodyV3();var a=(ObjectNode)root.at("/solution/steps/0");a.set("lines",JSON.read("[\"x=[неразборчиво]\"]"));
  a.set("analysis",JSON.read("{\"status\":\"uncertain\",\"explanation\":\"Не удалось прочитать\",\"caused_by\":[]}"));
  ((ObjectNode)root.at("/solution/steps/1")).set("analysis",JSON.read("{\"status\":\"ok\",\"explanation\":\"Верно\",\"caused_by\":[]}"));
  var doc=JSON.read(JSON.write(parse(root).document()));assertThat(doc.at("/analysis/block_reviews/0/status").asText()).isEqualTo("uncertain");assertThat(doc.at("/analysis/block_reviews/1/status").asText()).isEqualTo("correct");assertThat(doc.at("/analysis/findings").isEmpty()).isTrue();
 }
 @Test void rejectsV2UnknownFieldsMissingAnalysisAndBrokenDependencies(){
  assertThatThrownBy(()->parse(body())).isInstanceOf(ApiException.class);
  for(int i=0;i<5;i++){var r=bodyV3();switch(i){case 0->r.put("extra",true);case 1->((ObjectNode)r.at("/solution/steps/0")).remove("analysis");case 2->((ObjectNode)r.at("/solution/steps/1/analysis")).set("caused_by",JSON.read("[\"s2\"]"));case 3->((ObjectNode)r.at("/solution/steps/0/analysis")).put("status","uncertain");case 4->((ObjectNode)r.at("/grading")).put("score",3);}assertThatThrownBy(()->parse(r)).isInstanceOf(ApiException.class);}
 }
 @Test void navigationKeepsDiagramAndPageIdentityAcrossExpertEdits(){
  var wire=bodyV3();
  var first=IMAGES.getFirst().id();
  var second=java.util.UUID.randomUUID();
  var diagram=java.util.UUID.randomUUID();
  var images=java.util.List.of(IMAGES.getFirst(),new GradingGateway.Image(second,new byte[]{2},"image/jpeg"));
  wire.set("solution_image_ids",JSON.read(JSON.write(java.util.List.of(first,second))));
  wire.set("artifacts",JSON.read("""
      [{"id":"%s","kind":"diagram","source_image_id":"%s","bbox":{"x":0.1,"y":0.2,"width":0.5,"height":0.5},
        "media_type":"image/jpeg","byte_size":100,"width":32,"height":32,"sha256":"%s"}]
      """.formatted(diagram,first,"a".repeat(64))));
  ((ObjectNode)wire.at("/solution/steps/0")).set("figure",JSON.read("""
      {"kind":"image","artifact_id":"%s","alt":"Чертёж"}
      """.formatted(diagram)));
  var parsed=validator.parseV3(new GradingGateway.Response(JSON.write(wire),"mock","pin",null),
      TASK,images,"pin","mock",false);
  var navigation=JSON.read("""
      {"solution_image_ids":["%s","%s"],"navigation":[[{"page":2,"kind":"figure","bbox":[500,20,1000,1000]}],[]]}
      """.formatted(first,second));
  var backend=java.util.UUID.randomUUID();
  var result=validator.adapt(validator.withNavigation(parsed,navigation),d->backend);
  var edited=(ObjectNode)JSON.read(JSON.write(result.feedback()));
  var sources=edited.at("/ocr/blocks/0/sources");
  assertThat(sources).hasSize(2);
  assertThat(sources.get(0).path("image_id").asText()).isEqualTo(first.toString());
  assertThat(sources.get(1).path("image_id").asText()).isEqualTo(second.toString());
  assertThat(sources.get(1).path("kind").asText()).isEqualTo("figure");
  assertThat(edited.at("/ocr/blocks/0/content/image/artifact_id").asText()).isEqualTo(backend.toString());
  var basis=new org.botai.back.expert.ExpertGradingBasis(JSON);
  var original=JSON.read(JSON.write(validator.adapt(parsed,d->backend).feedback()));
  assertThat(basis.hash(edited)).isEqualTo(basis.hash(original));
  assertThat(basis.requestHash(1,edited)).isNotEqualTo(basis.requestHash(1,original));
  edited.put("origin","expert");
  new ExpertReviewDocument(JSON).validate(edited,java.util.List.of(first.toString(),second.toString()),2,true,
      java.util.Set.of(backend.toString()));
  ((ObjectNode)sources.get(0)).putNull("bbox");
  assertThat(basis.hash(edited)).isNotEqualTo(basis.hash(original));
 }
 @Test void rejectionHasNoGradeOrSolution(){var r=bodyV3();r.put("is_graded",false);r.put("rejection_reason","Нужно новое фото");r.putNull("solution");r.putNull("grading");assertThat(parse(r).graded()).isFalse();assertThat(parse(r).score()).isNull();r.set("solution",bodyV3().get("solution"));assertThatThrownBy(()->parse(r)).isInstanceOf(ApiException.class);}
}
