"""The GitHub mirror of in-app reports (issue #806 follow-up): one GitHub issue per report, no personal data."""
from unittest.mock import MagicMock, patch

import pytest
import requests

from app.services import github_issue_mirror as mirror


def _ok(number=42):
    response = MagicMock()
    response.json.return_value = {"number": number}
    return response


def test_not_configured_creates_nothing():
    with patch.object(mirror.settings, "GITHUB_TOKEN", None), patch("requests.post") as post:
        assert mirror.mirror_reported_issue("DEF-1", "Jobs", "Button fails", "HIGH", False) is None
    post.assert_not_called()


def test_creates_one_issue_with_ticket_and_no_personal_fields():
    with patch.object(mirror.settings, "GITHUB_TOKEN", "t"), \
         patch.object(mirror.settings, "GITHUB_ISSUES_REPO", "org/repo"), \
         patch("requests.post", return_value=_ok(77)) as post:
        number = mirror.mirror_reported_issue("DEF-9", "Jobs", "Create job fails\nmore detail", "HIGH", True,
                                              issue_type="BUG")
    assert number == 77
    url = post.call_args.args[0]
    payload = post.call_args.kwargs["json"]
    assert url == "https://api.github.com/repos/org/repo/issues"
    assert payload["title"] == "[DEF-9] Create job fails"
    assert "**DEF-9**" in payload["body"] and "Blocking production: yes" in payload["body"]
    assert "page" not in payload["body"].lower() and "@" not in payload["body"]
    assert payload["labels"] == ["reported-in-hrms", "blocking"]


def test_github_failure_is_raised_as_runtime_error_for_the_caller():
    with patch.object(mirror.settings, "GITHUB_TOKEN", "t"), \
         patch("requests.post", side_effect=requests.ConnectionError("down")):
        with pytest.raises(RuntimeError, match="DEF-2 is saved in HRMS"):
            mirror.mirror_reported_issue("DEF-2", "Jobs", "x", "LOW", False)
