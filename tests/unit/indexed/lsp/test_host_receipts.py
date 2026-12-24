from scripts.developer_eval_hosts import matches


def test_rejects_unissued_and_wrong_definition():
    point = {"line": 0, "character": 4}
    uri = "file:///probe/example.py"
    target = {
        "uri": uri,
        "range": {"start": point, "end": {"line": 0, "character": 10}},
    }
    assert not matches([], uri, 4)
    assert not matches([target], uri.replace("example", "other"), 4)
    assert not matches([target], uri, 5)
    assert matches([target], uri, 4)
