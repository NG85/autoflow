from unittest.mock import MagicMock

from app.repositories.department_mirror import DepartmentMirrorRepo


def _mock_session(rows):
    session = MagicMock()
    session.exec.return_value.all.return_value = rows
    return session


def test_ancestor_chain_includes_mirror_root():
    session = _mock_session(
        [
            ("child", "root", "子部门"),
            ("root", None, "根部门"),
        ]
    )
    result = DepartmentMirrorRepo().get_ancestor_chains_bulk(session, ["child"])
    assert result == {"child": [("child", "子部门"), ("root", "根部门")]}


def test_ancestor_chain_truncates_when_parent_missing_from_mirror():
    session = _mock_session(
        [
            ("child", "root-missing", "子部门"),
        ]
    )
    result = DepartmentMirrorRepo().get_ancestor_chains_bulk(session, ["child"])
    assert result == {"child": [("child", "子部门")]}


def test_ancestor_chain_unknown_when_start_not_in_mirror():
    session = _mock_session(
        [
            ("child", "root", "子部门"),
        ]
    )
    result = DepartmentMirrorRepo().get_ancestor_chains_bulk(session, ["ghost"])
    assert result == {"ghost": [("ghost", "未知部门")]}


def test_subtree_department_ids_normal_tree():
    session = _mock_session(
        [
            ("root", None),
            ("dept_a", "root"),
            ("dept_b", "root"),
            ("dept_a1", "dept_a"),
        ]
    )
    result = DepartmentMirrorRepo().get_subtree_department_ids(session, "root")
    assert set(result) == {"root", "dept_a", "dept_b", "dept_a1"}
    assert len(result) == 4


def test_subtree_department_ids_handles_self_cycle():
    session = _mock_session(
        [
            ("dept_chanpin", "dept_chanpin"),
            ("dept_sub", "dept_chanpin"),
        ]
    )
    result = DepartmentMirrorRepo().get_subtree_department_ids(session, "dept_chanpin")
    assert set(result) == {"dept_chanpin", "dept_sub"}
    assert len(result) == 2


def test_subtree_department_ids_handles_multi_node_cycle():
    session = _mock_session(
        [
            ("dept_a", "dept_b"),
            ("dept_b", "dept_a"),
            ("dept_c", "dept_b"),
        ]
    )
    result = DepartmentMirrorRepo().get_subtree_department_ids(session, "dept_a")
    assert set(result) == {"dept_a", "dept_b", "dept_c"}
    assert len(result) == 3
