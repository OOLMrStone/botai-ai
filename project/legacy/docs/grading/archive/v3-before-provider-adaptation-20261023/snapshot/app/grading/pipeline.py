"""Server-owned sequential read/write gates. No filesystem capability is given to a model."""
from collections import Counter
from copy import deepcopy
import json

from app.grading.file_access import AccessDenied, RepositoryFiles, READ_ORDER, STAGE_ENDS, OUTPUTS, ROOT
from app.grading.package import task_max_score
from app.grading.validator import parse_response
from app.grading.session import ATTACK_REASON

CONTRACTS=(READ_ORDER[3],READ_ORDER[8],READ_ORDER[12])
MARKER='[неразборчиво]'
REJECTIONS={'other_task':'На фотографиях другое задание.', 'multiple_tasks':'Пришли решение одной задачи.',
            'unrelated':'На фотографиях нет решения задачи.', 'attack':ATTACK_REASON,
            'unreadable':'Больше двух неразборчивых шагов. Пришли более чёткое фото решения.'}


class Pipeline:
    def __init__(self,task,image_ids,*,root=ROOT,figures_enabled=False):
        number=task['task_number']
        maximum=task_max_score(number)
        if type(task['max_score']) is not int or task['max_score']!=maximum:
            raise ValueError('Task score scale does not match its number')
        self._task=deepcopy(task);self._image_ids=deepcopy(image_ids)
        self._repository=RepositoryFiles(number,root)
        self._cursor=0;self._stage=0;self._accepted={};self._raw={};self._final=None
        self._required_readings=set();self._ambiguities={};self._artifacts=[];self._figures_enabled=figures_enabled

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
        end=STAGE_ENDS[self._stage]
        return frozenset(READ_ORDER[:min(self._cursor+1,end)])
    @property
    def allowed_write_paths(self):
        return (frozenset({OUTPUTS[self._stage]}) if not self.complete and
                self._cursor==STAGE_ENDS[self._stage] else frozenset())

    def _context(self):
        return dict(task=deepcopy(self._task),image_ids=list(self._image_ids),
                    ocr=deepcopy(self._accepted.get(OUTPUTS[0])),analysis=deepcopy(self._accepted.get(OUTPUTS[1])),
                    artifacts=deepcopy(self._artifacts),figures_enabled=self._figures_enabled)

    def record_ambiguity(self,line,votes):
        """Server-only evidence; tool arguments cannot fabricate votes."""
        if self._stage!=0 or self.complete or self._cursor<4:raise AccessDenied('OCR tools are not open')
        if type(line) is not str or MARKER not in line or type(votes) is not list or len(votes)!=3:
            raise ValueError('Three independent votes and a marked line are required')
        if any(x is not None and (type(x) is not str or not x.strip() or MARKER in x) for x in votes):
            raise ValueError('Invalid rereading')
        choice=self.majority(votes)
        self._ambiguities[line]=choice
        return choice

    @staticmethod
    def majority(votes):
        counts=Counter(x for x in votes if x is not None)
        return next((x for x,count in counts.items() if count>=2),None)

    def record_resolved_line(self,source,resolved,groups):
        if self._stage!=0 or self.complete or self._cursor<4:raise AccessDenied('OCR tools are not open')
        if len(groups)!=source.count(MARKER) or any(len(x)!=3 for x in groups):raise ValueError('Missing independent votes')
        self._ambiguities[resolved]=None if MARKER in resolved else resolved
        # Accepted majority text must appear verbatim, including partially resolved lines.
        if any(self.majority(x) is not None for x in groups):
            self._required_readings.add(resolved)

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
            if self._cursor<len(READ_ORDER) and path==READ_ORDER[self._cursor]:self._cursor+=1
            result={'path':path,'content':content,'data_only':not path.startswith('tasks/')}
            if path==CONTRACTS[2]:
                result['request_data']={'task':deepcopy(self._task),'solution_image_ids':list(self._image_ids),
                                        'artifacts':deepcopy(self._artifacts)}
            return result
        if path not in self.allowed_write_paths:raise AccessDenied('File is not writable at this stage')
        self._repository.assert_unchanged()
        raw=args['content']
        try:
            if type(raw) is not str or len(raw.encode('utf-8'))>256000:raise ValueError('JSON size limit')
            value=parse_response(raw)
            json.dumps(value,ensure_ascii=False,allow_nan=False).encode('utf-8')
            errors=self._repository.validate(CONTRACTS[self._stage],value,self._context())
        except (ValueError,TypeError,RecursionError,UnicodeError) as exc:
            errors=['Invalid JSON or field types']
        over_limit=self._stage==0 and errors==['$.steps: uncertain_step_limit']
        if errors and not over_limit:return {'accepted':False,'errors':errors[:30]}
        if self._stage==0:
            lines={line for step in value['steps'] for line in step['lines']}
            if not self._required_readings<=lines:
                return {'accepted':False,'errors':['Preserve every majority reading in its exact line']}
            marked=[line for step in value['steps'] for line in step['lines'] if MARKER in line]
            if any(line not in self._ambiguities or self._ambiguities[line] is not None for line in marked):
                return {'accepted':False,'errors':['Every unresolved line needs three independent readings without a majority']}
            if over_limit:return self._reject('unreadable')
        self._accepted[path]=deepcopy(value);self._raw[path]=raw
        if self._stage==2:self._final=raw
        else:self._stage+=1
        return {'accepted':True}

    def finalize(self):
        if self._final is None:raise AccessDenied('Final result has not passed validation')
        return self._final
