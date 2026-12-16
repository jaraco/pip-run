import os
import pathlib
import shutil

import pytest

from pip_run import launch


def test_with_path(tmp_path, capfd):
    params = ['-c', 'import sys; sys.stdout.write("\\n".join(sys.path))']
    res = launch.with_path(tmp_path, launch.infer_cmd(params))
    assert res == 0
    out, _ = capfd.readouterr()
    assert str(tmp_path) in out.split(os.linesep)


def test_with_path_result_code(tmp_path):
    """
    result code should be non-zero on error
    """
    params = ['-c', "raise ValueError()"]
    res = launch.with_path(tmp_path, launch.infer_cmd(params))
    assert res > 0


@pytest.fixture
def clean_pythonpath(monkeypatch):
    monkeypatch.delitem(os.environ, 'PYTHONPATH', raising=False)


def test_build_env(clean_pythonpath):
    os.environ['PYTHONPATH'] = 'something'
    env = launch._build_env(pathlib.Path('else'))
    expected = os.pathsep.join(('else', 'something'))
    assert env['PYTHONPATH'] == expected

    os.environ['PYTHONPATH'] = ''
    env = launch._build_env(pathlib.Path('something'))
    assert env['PYTHONPATH'] == 'something'

    initial = os.pathsep.join(['something', 'else'])
    os.environ['PYTHONPATH'] = initial
    env = launch._build_env(pathlib.Path('a'))
    expected = os.pathsep.join(['a', 'something', 'else'])
    assert env['PYTHONPATH'] == expected


def test_nonexistent_path(tmp_path):
    """
    Launching against a degenerate, nonexistent path should succeed.
    """
    launch.with_path(tmp_path / 'does-not-exist', launch.infer_cmd(['-c', 'pass']))


@pytest.mark.skipif(os.name != 'nt', reason='Windows executable resolution')
@pytest.mark.parametrize('command', ['test-pip-run-local', 'test-pip-run-local.exe'])
def test_with_path_runs_target_exe(tmp_path, command):
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    shutil.copyfile(os.environ['ComSpec'], bin_dir / 'test-pip-run-local.exe')
    cmd = launch.infer_cmd([f'!{command}', '/d', '/c', 'exit /b 37'])
    assert launch.with_path(tmp_path, cmd) == 37


@pytest.mark.skipif(os.name != 'nt', reason='Windows executable resolution')
def test_target_exe_preserves_explicit_and_non_target_commands(tmp_path, monkeypatch):
    target = tmp_path / 'target'
    cwd = tmp_path / 'cwd'
    target.joinpath('bin').mkdir(parents=True)
    cwd.mkdir()
    target.joinpath('bin', 'test-pip-run-local.exe').touch()
    cwd.joinpath('test-pip-run-other.exe').touch()
    monkeypatch.chdir(cwd)
    for name in (
        str(cwd / 'test-pip-run-local.exe'),
        r'.\test-pip-run-local.exe',
        r'subdir\test-pip-run-local.exe',
        'test-pip-run-other',
    ):
        cmd = [name, 'argument']
        assert launch._resolve_target_executable(target, cmd) == cmd
