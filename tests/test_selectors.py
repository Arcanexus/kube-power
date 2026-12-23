import pytest

from kube_power.selectors import matches, parse


@pytest.mark.parametrize(
    ("selector", "labels", "expected"),
    [
        ("", {}, True),
        ("job", {"job": "1"}, True),
        ("job", {"app": "web"}, False),
        ("!job", {"app": "web"}, True),
        ("!job", {"job": "1"}, False),
        ("a=b", {"a": "b"}, True),
        ("a==b", {"a": "b"}, True),
        ("a = b", {"a": "b"}, True),
        ("a=b", {"a": "c"}, False),
        ("a=", {"a": ""}, True),
        ("a!=b", {"a": "b"}, False),
        ("a!=b", {"a": "c"}, True),
        ("a!=b", {}, True),  # as Kubernetes: a missing label is not b
        ("a in (b, c)", {"a": "c"}, True),
        ("a in (b, c)", {"a": "d"}, False),
        ("a in (b, c)", {}, False),
        ("a notin (b,c)", {"a": "c"}, False),
        ("a notin (b,c)", {}, True),
        ("job,phase!=done", {"job": "1", "phase": "run"}, True),
        ("job,phase!=done", {"job": "1", "phase": "done"}, False),
        ("job,phase!=done", {"phase": "run"}, False),
        ("a in (b,c),example.com/x=1", {"a": "b", "example.com/x": "1"}, True),
    ],
)
def test_matches(selector, labels, expected):
    assert matches(labels, selector) is expected


@pytest.mark.parametrize("selector", ["a>1", "a in b", "a in ()", "a b", "=b", "a=b=c", "a,,b", "a,", "a in (b", "!a=b"])
def test_a_selector_kubernetes_would_refuse(selector):
    with pytest.raises(ValueError, match="label selector"):
        parse(selector)
