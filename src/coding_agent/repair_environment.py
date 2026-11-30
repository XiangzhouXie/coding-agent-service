"""Intercept the SDK's actual completion marker before accepting a submission."""

from collections.abc import Callable

from minisweagent.environments.docker import DockerEnvironment
from minisweagent.exceptions import InterruptAgentFlow

from coding_agent.candidate import submission_notes
from coding_agent.schemas import CandidateCheck


class CheckedDockerEnvironment(DockerEnvironment):
    def __init__(self, *, submission_check: Callable[[], CandidateCheck], **kwargs):
        self.submission_check = submission_check
        self.submission_checks = []
        super().__init__(**kwargs)

    def _check_finished(self, output: dict):
        lines = output.get("output", "").lstrip().splitlines()
        if lines and lines[0].strip() == "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT" and output["returncode"] == 0:
            check = self.submission_check()
            self.submission_checks.append(check.model_dump(mode="json"))
            if not check.ready_for_submission:
                notes = submission_notes(check)
                raise InterruptAgentFlow({
                    "role": "exit", "content": "提交前检查未通过：" + "；".join(notes),
                    "extra": {"exit_status": "SubmissionRejected", "submission": "", "reasons": notes},
                })
        super()._check_finished(output)
