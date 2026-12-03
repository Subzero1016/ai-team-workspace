"""CrewAI primitives with replay and workflow checkpoints owned by the platform."""

from crewai import Crew
from crewai.flow.flow import Flow, listen, start
from crewai.llms.providers.openai.completion import OpenAICompletion
from crewai.utilities.task_output_storage_handler import TaskOutputStorageHandler
from pydantic import PrivateAttr, model_validator


class ConnectionCheckLLM(OpenAICompletion):
    """One short completion for the model settings page."""

    _usage_reported = PrivateAttr(default=False)

    @model_validator(mode="after")
    def _init_clients(self):
        # The pinned provider lazily creates its sync client on the first call.
        return self

    def close(self):
        if self._client is not None:
            self._client.close()

    def _extract_openai_token_usage(self, response):
        receipt = getattr(response, "usage", None)
        if receipt is not None and all(
            isinstance(getattr(receipt, field, None), int) for field in ("prompt_tokens", "completion_tokens")
        ):
            self._usage_reported = True
        return super()._extract_openai_token_usage(response)


class LocalReplay(TaskOutputStorageHandler):
    """Crew replay is limited to the current kickoff instance."""

    def __init__(self):
        self.rows = {}

    def add(self, task, output, task_index, inputs=None, was_replayed=False):
        self.rows[task_index] = {
            "task_id": str(task.id),
            "task_key": task.key,
            "output": output,
            "task_index": task_index,
            "inputs": inputs or {},
            "was_replayed": was_replayed,
        }

    def reset(self):
        self.rows.clear()

    def update(self, task_index, log):
        self.rows[task_index] = log

    def load(self):
        return list(self.rows.values())


class IsolatedCrew(Crew):
    _task_output_handler = PrivateAttr(default_factory=LocalReplay)


class DispatchFlow(Flow):
    """One transactional transition of a persisted workflow."""

    def __init__(self, db, run, children):
        super().__init__(tracing=False)
        self.db = db
        self.run = run
        self.children = children

    @start()
    async def dispatch(self):
        from .workflow import dispatch

        return dispatch(self.db, self.run, self.children)

    @listen(dispatch)
    async def save_progress(self, states):
        from .workflow import checkpoint

        checkpoint(self.db, self.run, states, self.children)
        return self.run.status
