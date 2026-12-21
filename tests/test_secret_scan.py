import secrets
import shutil
import string

import pytest

from factory.secret_scan import file_at, gitleaks

DIFF = """diff --git a/README.md b/README.md
+++ b/README.md
@@ -1 +1,2 @@
+hello
diff --git a/app/config.py b/app/config.py
+++ b/app/config.py
@@ -0,0 +1 @@
+TOKEN = "{token}"
"""


def test_file_at_maps_a_diff_line_to_its_file():
    assert file_at(DIFF, 4) == "README.md"
    assert file_at(DIFF, 8) == "app/config.py"
    assert file_at("no headers", 1) == "?"


async def test_missing_gitleaks_fails_closed(monkeypatch):
    monkeypatch.setattr("factory.secret_scan.GITLEAKS", ["gitleaks-does-not-exist"])
    with pytest.raises(RuntimeError, match="refusing to push unscanned"):
        await gitleaks(DIFF)


@pytest.mark.skipif(shutil.which("gitleaks") is None, reason="gitleaks not installed")
async def test_gitleaks_finds_a_token_and_names_its_file():
    alphabet = string.ascii_letters + string.digits
    token = "ghp_" + "".join(secrets.choice(alphabet) for _ in range(36))  # fake, random
    assert await gitleaks(DIFF.format(token=token)) == ["github-pat in app/config.py"]
    assert await gitleaks(DIFF.format(token="not a secret")) == []
