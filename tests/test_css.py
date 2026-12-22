"""The style sheet as a browser reads it: a comment left open silently drops the rules that follow it."""

import re
from pathlib import Path

CSS = (Path(__file__).parent.parent / "src/kube_power/web/static/kube-power.css").read_text(encoding="utf-8")
COMMENT = re.compile(r"/\*.*?\*/", re.S)


def test_no_comment_hides_a_rule():
    assert [c for c in COMMENT.findall(CSS) if "{" in c or "/*" in c[2:]] == []
    rules = COMMENT.sub("", CSS)
    assert "/*" not in rules and "*/" not in rules
    assert rules.count("{") == rules.count("}")


def test_the_detail_panel_and_the_messages_float_over_the_page():
    rules = COMMENT.sub("", CSS)
    for name in (".drawer", ".toast"):
        rule = re.search(rf"^{re.escape(name)} \{{(.*?)\}}", rules, re.S | re.M)
        assert rule and "position: fixed" in rule[1], name
