from swarmtest.classify import classify


def test_a_real_assertion_is_substantive():
    assert classify("from m import add\n\ndef test_add():\n    assert add(1, 2) == 3\n") == "substantive"


def test_callability_is_tautological():
    assert classify("from m import add\n\ndef test_add():\n    assert callable(add)\n") == "tautological"


def test_is_not_none_is_tautological():
    assert classify("from m import add\n\ndef test_add():\n    assert add(1, 2) is not None\n") == "tautological"


def test_a_file_with_no_assertions_is_tautological():
    assert classify("def test_nothing():\n    pass\n") == "tautological"


def test_raises_is_substantive():
    source = (
        "import pytest\n\nfrom m import add\n\n\n"
        "def test_add():\n    with pytest.raises(TypeError):\n        add(1)\n"
    )
    assert classify(source) == "substantive"


def test_broken_source_is_unclear():
    assert classify("def test_x(:\n") == "unclear"
