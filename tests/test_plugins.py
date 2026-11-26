"""Tests for explicit, failure-tolerant plugin loading."""

import pytest

import app.plugins as plugins
from app.handlers import execute, get_handler, registry

GOOD_PLUGIN = '''
from app.handlers import Handler

def register_handlers(registry):
    registry['plugin_echo'] = Handler(
        name='plugin_echo',
        func=lambda payload: {'echo': payload},
        description='Echo from a plugin',
        example={'value': 'demo'},
    )
'''

BROKEN_PLUGIN = '''
def register_handlers(registry):
    raise RuntimeError('plugin exploded')
'''

HIDDEN_PLUGIN = '''
raise AssertionError('plugins starting with an underscore must be skipped')
'''


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch):
    saved = dict(registry)
    registry.clear()
    monkeypatch.delenv('PEACLOUD_PLUGINS_DIR', raising=False)
    yield
    registry.clear()
    registry.update(saved)


def _write(tmp_path, name, source):
    path = tmp_path / name
    path.write_text(source, encoding='utf-8')
    return path


def test_loading_is_explicit_and_reports_each_plugin(tmp_path):
    _write(tmp_path, 'good_plugin.py', GOOD_PLUGIN)
    _write(tmp_path, 'broken_plugin.py', BROKEN_PLUGIN)
    _write(tmp_path, '_hidden.py', HIDDEN_PLUGIN)

    # Writing a plugin file must not run it at import time.
    assert get_handler('plugin_echo') is None

    report = plugins.load_plugins(tmp_path)

    assert report['loaded'] == ['good_plugin.py']
    assert report['skipped'] == ['_hidden.py']
    assert len(report['failed']) == 1
    assert report['failed'][0]['file'] == 'broken_plugin.py'
    assert 'RuntimeError' in report['failed'][0]['error']
    assert 'plugin exploded' in report['failed'][0]['error']
    assert execute('plugin_echo', {'value': 1}) == {'echo': {'value': 1}}


def test_syntax_error_plugin_does_not_crash_loader(tmp_path):
    _write(tmp_path, 'syntax_plugin.py', 'def broken(:\n')
    report = plugins.load_plugins(tmp_path)
    assert report['loaded'] == []
    assert report['failed'][0]['file'] == 'syntax_plugin.py'
    assert 'SyntaxError' in report['failed'][0]['error']


def test_plugin_without_register_hook_is_harmless(tmp_path):
    _write(tmp_path, 'no_register.py', 'SOME_CONSTANT = 1\n')
    report = plugins.load_plugins(tmp_path)
    assert report == {'loaded': ['no_register.py'], 'failed': [], 'skipped': []}


def test_load_plugins_from_env(tmp_path, monkeypatch):
    _write(tmp_path, 'env_plugin.py', GOOD_PLUGIN.replace('plugin_echo', 'env_echo'))
    monkeypatch.setenv('PEACLOUD_PLUGINS_DIR', str(tmp_path))

    report = plugins.load_plugins_from_env()

    assert report['loaded'] == ['env_plugin.py']
    assert get_handler('env_echo') is not None


def test_missing_plugin_directory_is_a_noop(tmp_path, monkeypatch):
    missing = tmp_path / 'missing'
    monkeypatch.setenv('PEACLOUD_PLUGINS_DIR', str(missing))
    assert plugins.load_plugins_from_env() == {
        'loaded': [], 'failed': [], 'skipped': [],
    }
    assert plugins.load_plugins(missing) == {
        'loaded': [], 'failed': [], 'skipped': [],
    }
