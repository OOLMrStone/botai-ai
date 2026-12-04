"""Server-owned sequential read/write gates. No filesystem capability is given to a model."""
from collections import Counter
from copy import deepcopy
import json
import re

from app.grading.file_access import AccessDenied, RepositoryFiles, OUTPUTS, ROOT
from app.grading.package import task_max_score
from app.grading.validator import parse_json
from app.grading.session import ATTACK_REASON

CONTRACTS=('tasks/{task_number}/contracts/ocr_contract.py',
           'tasks/common/contracts/analysis_contract.py','tasks/common/contracts/result_contract.py')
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
        self._stage_ends=(self.read_order.index('tasks/common/prompts/analysis.md'),
                          self.read_order.index('tasks/common/prompts/grading.md'),len(self.read_order))
        self._cursor=0;self._stage=0;self._accepted={};self._raw={};self._final=None
        self._readings={};self._artifacts=[];self._selected_artifacts=None
        self._figures_enabled=figures_enabled

    @property
    def task_number(self):return self._task['task_number']
    @property
    def stage(self):return self._stage
    @property
    def complete(self):return self._final is not None
    @property
    def accepted_results(self):return deepcopy(self._accepted)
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
                    artifacts=self._artifact_manifest(),figures_enabled=self._figures_enabled)

    def _artifact_manifest(self):
        return deepcopy(self._artifacts if self._selected_artifacts is None else self._selected_artifacts)

    def prepare_stage(self):
        """Load the current stage's files on the server; commit readiness only after all load."""
        if self.complete:raise AccessDenied('Run is complete')
        self._repository.assert_unchanged()
        start=0 if self._stage==0 else self._stage_ends[self._stage-1]
        end=self._stage_ends[self._stage]
        paths=list(self.read_order[start:end])
        main='tasks/common/prompts/main.md'
        if main not in paths:paths.insert(0,main)
        instructions=[];files=[]
        for path in paths:
            if path.startswith('tasks/'):
                instructions.append({'path':path,'content':self._repository.read(path)})
            elif path=='statement.md':files.append({'path':path,'content':self._task['statement']})
            elif path=='solution.md':
                files.append({'path':path,'content':json.dumps(dict(answer=self._task['reference_answer'],solution=self._task['reference_solution']),ensure_ascii=False)})
            else:files.append({'path':path,'content':self._raw[path]})
        data={'files':files}
        if self._stage==0:
            data.update(solution_image_ids=list(self._image_ids),figures_enabled=self._figures_enabled)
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
        if self._stage==0:return await self._accept_result(raw)
        try:
            value=candidate_json(raw)
            json.dumps(value,ensure_ascii=False,allow_nan=False).encode('utf-8')
            context=self._context();contract=CONTRACTS[self._stage]
            errors=self._repository.contract_call(contract,'validate_response',value,context)
            if errors:return {'accepted':False,'errors':errors[:30]}
            assembled=self._repository.contract_call(contract,'assemble_response',value,context)
            assembled_raw=json.dumps(assembled,ensure_ascii=False,allow_nan=False)
        except (ValueError,TypeError,KeyError,RecursionError,UnicodeError):
            return {'accepted':False,'errors':['$: invalid stage response']}
        return await self._accept_result(assembled_raw)

    def reading_address(self,step_id,line_index):
        if self._stage!=0 or self.complete or self._cursor<4:raise AccessDenied('OCR tools are not open')
        if (type(step_id) is not str or not re.fullmatch(r's[1-9][0-9]{0,2}',step_id)
                or type(line_index) is not int or not 0<=line_index<64):
            raise AccessDenied('Invalid reading address: step_id s1..s999 and line_index 0..63 required')
        return step_id,line_index

    @staticmethod
    def majority(votes):
        counts=Counter(x for x in votes if x is not None)
        return next((x for x,count in counts.items() if count>=2),None)

    def record_resolved_line(self,source,resolved,groups,*,step_id,line_index):
        address=self.reading_address(step_id,line_index)
        if len(groups)!=source.count(MARKER) or any(len(x)!=3 for x in groups):raise ValueError('Missing independent votes')
        # Readers supply ordinary text. The main OCR owns its mathematical markup.
        # Commit only completed evidence; a rereading replaces the same location.
        self._readings[address]={'source':source,'resolved':resolved,
                                 'unresolved':sum(self.majority(x) is None for x in groups)}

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
        self._final=json.dumps(result,ensure_ascii=False);self.rejection=reason
        return {'accepted':False,'rejected':True,'reason':reason}

    async def execute(self,name,args):
        if self.complete:raise AccessDenied('Run is complete')
        fields={'read_file':{'path'},'write_file':{'path','content'},'reject_submission':{'reason'}}
        if name not in fields or type(args) is not dict or set(args)!=fields[name]:
            raise AccessDenied('Unknown tool or arguments')
        if name=='reject_submission':
            if not self._cursor or self._stage>1:raise AccessDenied('Rejection is closed')
            # Unreadability is decided by validated OCR step count, never a model bypass.
            if args['reason']=='unreadable':raise AccessDenied('Submit OCR for the unreadability check')
            return self._reject(args['reason'])
        path=args['path']
        if type(path) is not str:raise AccessDenied('Expected an exact path')
        if name=='read_file':
            if path not in self.allowed_read_paths:raise AccessDenied('File is not open at this stage')
            if path.startswith('tasks/'):content=self._repository.read(path)
            elif path=='statement.md':content=self._task['statement']
            elif path=='solution.md':content=json.dumps(dict(answer=self._task['reference_answer'],solution=self._task['reference_solution']),ensure_ascii=False)
            else:content=self._raw[path]
            if self._cursor<len(self.read_order) and path==self.read_order[self._cursor]:self._cursor+=1
            result={'path':path,'content':content,'data_only':not path.startswith('tasks/')}
            if path==CONTRACTS[2]:
                result['request_data']={'task':deepcopy(self._task),'solution_image_ids':list(self._image_ids),
                                        'artifacts':self._artifact_manifest()}
            return result
        if path not in self.allowed_write_paths:raise AccessDenied('File is not writable at this stage')
        return await self._accept_result(args['content'])

    async def _accept_result(self,raw):
        """Only this acceptance boundary can advance a stage or publish the final JSON."""
        path=OUTPUTS[self._stage]
        self._repository.assert_unchanged()
        try:
            value=candidate_json(raw)
        except ValueError as exc:
            return {'accepted':False,'errors':[str(exc)]}
        except (TypeError,RecursionError,UnicodeError):
            return {'accepted':False,'errors':['$.content: invalid_json_encoding']}
        try:
            json.dumps(value,ensure_ascii=False,allow_nan=False).encode('utf-8')
            errors=self._repository.validate(CONTRACTS[self._stage],value,self._context())
        except (ValueError,TypeError,RecursionError,UnicodeError) as exc:
            errors=['Invalid JSON or field types']
        over_limit=self._stage==0 and errors==['$.steps: uncertain_step_limit']
        if errors and not over_limit:return {'accepted':False,'errors':errors[:30]}
        if self._stage==0:
            lines={(step['id'],j):(i,line) for i,step in enumerate(value['steps']) for j,line in enumerate(step['lines'])}
            errors=[]
            for address,evidence in self._readings.items():
                if address not in lines:
                    errors.append(f'$.steps: reading_line_missing: preserve address {address[0]}.lines[{address[1]}]')
                else:
                    i,line=lines[address]
                    if line.count(MARKER)!=evidence['unresolved']:
                        errors.append(f'$.steps[{i}].lines[{address[1]}]: reading_marker_count: expected {evidence["unresolved"]} unresolved markers')
            for address,(i,line) in lines.items():
                if MARKER in line and address not in self._readings:
                    errors.append(f'$.steps[{i}].lines[{address[1]}]: reading_evidence_missing: call resolve_ambiguity for this address')
            if errors:return {'accepted':False,'errors':errors[:30]}
            if over_limit:return self._reject('unreadable')
            # Freeze only referenced crop metadata; retain the created pool and private trace.
            # Accepted OCR bytes, fields, and artifact identifiers are never rewritten.
            used={step['figure']['artifact_id'] for step in value['steps']
                  if step['figure'] is not None and step['figure']['kind']=='image'}
            self._selected_artifacts=deepcopy([a for a in self._artifacts if a['id'] in used])
        self._accepted[path]=deepcopy(value);self._raw[path]=raw
        if self._stage==2:self._final=raw
        else:self._stage+=1
        return {'accepted':True}

    def finalize(self):
        if self._final is None:raise AccessDenied('Final result has not passed validation')
        return self._final
