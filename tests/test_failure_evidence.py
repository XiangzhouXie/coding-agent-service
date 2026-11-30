"""Keep useful assertions in model feedback and exclude unrelated build output."""

from coding_agent.schemas import AcceptanceReport
from coding_agent.schemas import TestResult as Result
from coding_agent.test_evidence import MAX_DIAGNOSTIC_CHARS
from coding_agent.test_evidence import test_diagnostics as diagnostics


def failed_result(stdout="", stderr=""):
    return Result(
        expected_checks=2, returncode=1, stdout=stdout, stderr=stderr,
        report=AcceptanceReport(passed=1, total=2, failures=[{"check": "test_collision"}]),
    )


def test_unittest_assertion_survives_large_build_log_and_split_streams():
    result = failed_result(
        stdout="unrelated build output\n" * 10000,
        stderr=(
            "FAIL: test_collision (MigrationTests)\n" + "-" * 70 + "\n"
            "Traceback (most recent call last):\n"
            "  File 'tests.py', line 12, in test_collision\n"
            "AssertionError: expected warning was not printed\n\n"
            "Ran 2 tests in 0.1s\nFAILED (failures=1)\n"
        ),
    )
    excerpt = diagnostics(result)
    assert "expected warning was not printed" in excerpt
    assert "unrelated build output" not in excerpt
    assert "Ran 2 tests" not in excerpt
    assert len(excerpt) <= MAX_DIAGNOSTIC_CHARS


def test_pytest_failure_evidence_is_bounded_and_success_has_no_failure_context():
    result = failed_result(stdout="===== FAILURES =====\n" + "AssertionError: x\n" * 1000)
    assert "AssertionError: x" in diagnostics(result)
    assert len(diagnostics(result)) <= MAX_DIAGNOSTIC_CHARS
    result.returncode = 0
    result.report = AcceptanceReport(passed=2, total=2, failures=[])
    assert diagnostics(result) == ""


def test_feedback_excerpt_preserves_multiple_failure_blocks():
    result = failed_result(stderr=(
        "FAIL: first\nAssertionError: first\n" + "=" * 70 + "\n"
        "ERROR: second\nValueError: second\nRan 2 tests\n"
    ))
    assert "AssertionError: first" in diagnostics(result)
    assert "ValueError: second" in diagnostics(result)
