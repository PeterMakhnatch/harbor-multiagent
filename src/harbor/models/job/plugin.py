from __future__ import annotations

from abc import ABC, abstractmethod
from keyword import iskeyword
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from harbor.job import Job
    from harbor.models.job.result import JobResult


@runtime_checkable
class JobPlugin(Protocol):
    async def on_job_start(self, job: Job) -> None: ...

    async def on_job_end(self, job_result: JobResult) -> None: ...


class BaseJobPlugin(ABC):
    def __init__(self, **kwargs: Any) -> None:
        for key in kwargs:
            if not key.isidentifier() or iskeyword(key):
                raise ValueError("kwargs keys must be valid Python identifiers")

    @abstractmethod
    async def on_job_start(self, job: Job) -> None: ...

    @abstractmethod
    async def on_job_end(self, job_result: JobResult) -> None: ...
