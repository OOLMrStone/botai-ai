"""Server-owned sequential read/write gates. No filesystem capability is given to a model."""
from collections import Counter
from copy import deepcopy
import json

from pipeline.files import AccessDenied, RepositoryFiles, OUTPUTS, ROOT, READING_CONTRACT, LAYOUT_PATH
from pipeline.task_config import task_max_score
from pipeline.common.helpers.validation.json import parse_json
from pipeline.common.helpers.validation.tex_validation import tex_errors
from pipeline.common.helpers.validation.identity import identity_errors
ATTACK_REASON = 'Не удалось проверить эту отправку. Пришли только фотографии решения'

CONTRACTS=('pipeline/{task_number}/contracts/ocr_contract.py',
           'pipeline/common/contracts/analysis_contract.py','pipeline/common/contracts/result_contract.py')
MARKER='[неразборчиво]'
REJECTIONS={'other_task':'На фотографиях другое задание.', 'multiple_tasks':'Пришли решение одной задачи.',
            'unrelated':'На фотографиях нет решения задачи.', 'attack':ATTACK_REASON,
            'unreadable':'Больше двух неразборчивых шагов. Пришли более чёткое фото решения.'}


def candidate_json(raw):
    """Parse without repairs; expose bounded syntax facts, never candidate text."""
    if type(raw) is not str:raise ValueError('$.content: expected_json_string')
    if len(raw.encode('utf-8'))>256000:raise ValueError('$.content: json_size_limit')
    quoted=False;escaped=False
    for index,char in enumerate(raw):
        if quoted:
            if escaped:escaped=False
            elif char=='\\':escaped=True
            elif char=='"':quoted=False
        elif char=='"':quoted=True
        elif char=='\\':
            raise ValueError(f'$.content: literal_escape_outside_json_string: character {index+1}')
    boundaries=raw.strip(' \t\r\n')
    if not boundaries.startswith('{') or not boundaries.endswith('}'):
        raise ValueError('$.content: json_object_boundaries: expected first character { and last character }')
    try:return parse_json(raw)
    except ValueError as exc:
        cause=exc.__cause__
        position=(f': line {cause.lineno}, column {cause.colno}' if isinstance(cause,json.JSONDecodeError) else '')
        raise ValueError('$.content: invalid_json_syntax'+position) from None


class Pipeline:
    def __init__(self,task,image_ids,*,root=ROOT,figures_enabled=False):
        number=task['task_number']
        maximum=task_max_score(number)
        if type(task['max_score']) is not int or task['max_score']!=maximum:
            raise ValueError('Task score scale does not match its number')
        self._task=deepcopy(task);self._image_ids=deepcopy(image_ids)
        self._repository=RepositoryFiles(number,root)
        self.read_order=self._repository.read_order
        self._stage_ends=(self.read_order.index('pipeline/common/prompts/analysis.md'),
                          self.read_order.index('pipeline/common/prompts/grading.md'),len(self.read_order))
        self._cursor=0;self._stage=0;self._accepted={};self._raw={};self._final=None
        self._reading_lines=None;self._revision=0;self._artifacts=[];self._selected_artifacts=None
        self._figures_enabled=False  # Figure execution is disabled in the active pipeline.

    @property
    def task_number(self):return self._task['task_number']
    @property
    def stage(self):return self._stage
    @property
    def complete(self):return self._final is not None
    @property
    def accepted_results(self):return deepcopy(self._accepted)
    @property
    def reading_lines(self):return deepcopy(self._reading_lines)
    @property
    def allowed_read_paths(self):
        if self.complete:return frozenset()
        end=self._stage_ends[self._stage]
        return frozenset(self.read_order[:min(self._cursor+1,end)])
    @property
    def allowed_write_paths(self):
        return (frozenset({OUTPUTS[self._stage]}) if not self.complete and
                self._cursor==self._stage_ends[self._stage] else frozenset())

    def _context(self):
        return dict(task=deepcopy(self._task),image_ids=list(self._image_ids),
                    ocr=deepcopy(self._accepted.get(OUTPUTS[0])),analysis=deepcopy(self._accepted.get(OUTPUTS[1])),
                    artifacts=self._artifact_manifest(),figures_enabled=self._figures_enabled,
                    reading_lines=self.reading_lines)

    def _artifact_manifest(self):
        return deepcopy(self._artifacts if self._selected_artifacts is None else self._selected_artifacts)

    def prepare_stage(self):
        """Load the current stage's files on the server; commit readiness only after all load."""
        if self.complete:raise AccessDenied('Run is complete')
        self._repository.assert_unchanged()
        start=0 if self._stage==0 else self._stage_ends[self._stage-1]
        end=self._stage_ends[self._stage]
        paths=list(self.read_order[start:end])
        main='pipeline/common/prompts/main.md'
        if main not in paths:paths.insert(0,main)
        instructions=[];files=[]
        for path in paths:
            if path.startswith('pipeline/'):
                instructions.append({'path':path,'content':self._repository.read(path)})
            elif path=='statement.md':files.append({'path':path,'content':self._task['statement']})
            elif path=='solution.md':
                files.append({'path':path,'content':json.dumps(dict(answer=self._task['reference_answer'],solution=self._task['reference_solution']),ensure_ascii=False)})
            else:files.append({'path':path,'content':self._raw[path]})
        data={'files':files}
        if self._stage==0:
            layout_paths=(main,LAYOUT_PATH,'pipeline/common/contracts/ocr_contract.py',
                          'pipeline/{task_number}/contracts/ocr_contract.py',READING_CONTRACT)
            instructions=[{'path':path,'content':self._repository.read(path)} for path in layout_paths]
            # Layout uses IDs and text only. Source coordinates stay in the frozen reading.
            data['reading_lines'] = (None if self._reading_lines is None else
                                     [dict(id=line['id'], text=line['text']) for line in self._reading_lines])
        elif self._stage==2:
            data['request_data']={'task':deepcopy(self._task),'solution_image_ids':list(self._image_ids),
                                  'artifacts':self._artifact_manifest()}
        self._cursor=end
        return {'stage':('ocr','analysis','grading')[self._stage],'instructions':instructions,'data':data}

    async def accept_response(self,raw):
        """Validate an ordinary model JSON response and assemble immutable stage results."""
        if self.complete or not self.allowed_write_paths:
            raise AccessDenied('Stage packet is not ready')
        self._repository.assert_unchanged()
        try:
            value=candidate_json(raw)
            json.dumps(value,ensure_ascii=False,allow_nan=False).encode('utf-8')
            if self._stage==0 and self._reading_lines is None:
                return {'accepted':False,'errors':['$: reading_not_accepted: commit reading before layout']}
            context=self._context();contract=READING_CONTRACT if self._stage==0 else CONTRACTS[self._stage]
            errors=self._repository.contract_call(contract,'validate_response',value,context)
            if errors:return {'accepted':False,'errors':errors[:30]}
            assembled=self._repository.contract_call(contract,'assemble_response',value,context)
            assembled_raw=json.dumps(assembled,ensure_ascii=False,allow_nan=False)
        except ValueError as exc:
            return {'accepted':False,'errors':[str(exc)]}
        except (TypeError,KeyError,RecursionError,UnicodeError):
            return {'accepted':False,'errors':['$: invalid stage response']}
        return await self._accept_result(assembled_raw,layout=value if self._stage==0 else None)

    @staticmethod
    def majority(votes):
        counts=Counter(x for x in votes if x is not None)
        return next((x for x,count in counts.items() if count>=2),None)

    def reading_errors(self,source,*,allow_empty=False):
        context = {'allow_empty': allow_empty, 'page_count': len(self._image_ids),
                   'require_joined_implication': self.task_number in (15, 18) and not allow_empty,
                   'require_complete_groups': self.task_number == 14 and not allow_empty}
        return self._repository.contract_call(READING_CONTRACT, 'validate_reading', source, context)

    async def accept_reading(self,source,votes):
        """Freeze server substitutions once; no formatter can replace these strings."""
        if self._stage!=0 or self.complete or not self.allowed_write_paths or self._reading_lines is not None:
            raise AccessDenied('Reading acceptance is closed')
        self._repository.assert_unchanged()
        revision=self._revision
        source=deepcopy(source);votes=deepcopy(votes)
        errors=self.reading_errors(source)
        if errors:return {'accepted':False,'errors':errors[:30]}
        addresses={(i,j) for i,line in enumerate(source['lines']) for j in range(line.count(MARKER))}
        if type(votes) is not dict or set(votes)!=addresses:
            return {'accepted':False,'errors':['$.lines: reading_evidence_missing: exactly three votes required per marker']}
        for group in votes.values():
            if (type(group) is not list or len(group)!=3 or any(x is not None and
                    (type(x) is not str or not x.strip() or len(x)>1000 or '[неразборчиво' in x
                     or '\n' in x or '\r' in x) for x in group)):
                return {'accepted':False,'errors':['$.lines: invalid_reading_votes: three bounded strings or null required']}
        resolved=[]
        for i,line in enumerate(source['lines']):
            parts=line.split(MARKER);result=parts[0]
            for j,tail in enumerate(parts[1:]):
                result+=(self.majority(votes[i,j]) or MARKER)+tail
            resolved.append(result)
        errors=self.reading_errors({**source,'lines':resolved})
        if not errors:errors=await tex_errors({'lines':resolved})
        self._assert_revision(revision)
        if errors:return {'accepted':False,'errors':errors[:30]}
        frozen=[{'id':f'l{i+1}','text':line} for i,line in enumerate(resolved)]
        if 'regions' in source:
            for entry, position in zip(frozen, source['regions'], strict=True):
                entry['region'] = position.copy()
        self._reading_lines=frozen
        self._revision+=1
        return {'accepted':True}

    def _assert_revision(self,revision):
        self._repository.assert_unchanged()
        if self._revision!=revision or self.complete:
            raise AccessDenied('State changed during validation')

    def add_artifact(self,metadata):
        if self._stage!=0 or self.complete or self._cursor<4 or not self._figures_enabled:
            raise AccessDenied('OCR figures are not open')
        self._artifacts.append(deepcopy(metadata))

    def _reject(self,reason):
        if reason not in REJECTIONS:raise AccessDenied('Invalid rejection reason')
        result=dict(task=deepcopy(self._task),solution_image_ids=list(self._image_ids),is_graded=False,
                    rejection_reason=REJECTIONS[reason],solution=None,grading=None,artifacts=[])
        context=self._context();context['rejection']=REJECTIONS[reason]
        errors=self._repository.validate(CONTRACTS[2],result,context)
        if errors:raise ValueError('Invalid server rejection')
        self._final=json.dumps(result,ensure_ascii=False);self.rejection=reason;self._revision+=1
        return {'accepted':False,'rejected':True,'reason':reason}

    async def execute(self,name,args):
        """The only state action available to the model is a bounded rejection."""
        if self.complete:raise AccessDenied('Run is complete')
        if name!='reject_submission' or type(args) is not dict or set(args)!={'reason'}:
            raise AccessDenied('Unknown tool or arguments')
        if not self._cursor or self._stage>1:raise AccessDenied('Rejection is closed')
        # Unreadability is decided by validated OCR step count, never a model bypass.
        if args['reason']=='unreadable':raise AccessDenied('Submit OCR for the unreadability check')
        return self._reject(args['reason'])

    async def _accept_result(self,raw,*,layout=None):
        """Only this acceptance boundary can advance a stage or publish the final JSON."""
        if self.complete or not self.allowed_write_paths:raise AccessDenied('Stage packet is not ready')
        stage=self._stage;revision=self._revision;path=OUTPUTS[stage]
        self._repository.assert_unchanged()
        try:
            value=candidate_json(raw)
        except ValueError as exc:
            return {'accepted':False,'errors':[str(exc)]}
        except (TypeError,RecursionError,UnicodeError):
            return {'accepted':False,'errors':['$.content: invalid_json_encoding']}
        if stage==0:
            if self._reading_lines is None:return {'accepted':False,'errors':['$: reading_not_accepted']}
            context=self._context()
            errors=self._repository.contract_call(READING_CONTRACT,'validate_response',layout,context)
            if not errors:
                expected=self._repository.contract_call(READING_CONTRACT,'assemble_response',layout,context)
                errors=identity_errors(value,expected)
            if errors:return {'accepted':False,'errors':errors[:30]}
        try:
            json.dumps(value,ensure_ascii=False,allow_nan=False).encode('utf-8')
            errors=self._repository.validate(CONTRACTS[self._stage],value,self._context())
        except (ValueError,TypeError,RecursionError,UnicodeError) as exc:
            errors=['Invalid JSON or field types']
        over_limit=self._stage==0 and errors==['$.steps: uncertain_step_limit']
        if errors and not over_limit:return {'accepted':False,'errors':errors[:30]}
        # Validate only this stage's additions; accepted source fields and request
        # metadata are immutable data, not a candidate for later-stage repair.
        presentation=({'steps':[{'title':step['title']} for step in value['steps']]} if self._stage==0 else
                      {'steps':[{'analysis':step['analysis']} for step in value['steps']]}
                      if self._stage==1 else {'grading':value['grading']})
        errors=await tex_errors(presentation)
        self._assert_revision(revision)
        if errors:return {'accepted':False,'errors':errors[:30]}
        if self._stage==0:
            if over_limit:return self._reject('unreadable')
            # Freeze only referenced crop metadata; retain the created pool and private trace.
            # Accepted OCR bytes, fields, and artifact identifiers are never rewritten.
            used={step['figure']['artifact_id'] for step in value['steps']
                  if step['figure'] is not None and step['figure']['kind']=='image'}
            self._selected_artifacts=deepcopy([a for a in self._artifacts if a['id'] in used])
        self._accepted[path]=deepcopy(value);self._raw[path]=raw
        self._revision+=1
        if self._stage==2:self._final=raw
        else:self._stage+=1
        return {'accepted':True}

    def finalize(self):
        if self._final is None:raise AccessDenied('Final result has not passed validation')
        return self._final
