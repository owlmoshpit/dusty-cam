"""Smoke tests for the `dusty cam` plugin and the standalone `dusty-cam` command.

The behaviour of the generator itself is tested from the firmware side
(firmware/cameras/*/tests/test_dustygen*.py), against the real camera manifests.

    uv run --no-project --with pytest python -m pytest cli/tests -q
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

CLI = Path(__file__).resolve().parents[1]
REPO = CLI.parent
sys.path.insert(0, str(CLI))

from dusty_cam import cli, plugin, register  # noqa: E402


def _options(parser):
    return sorted(s for act in parser._actions for s in act.option_strings)


def _core_like_parser():
    """What the dusty core does: a top-level parser with subcommands."""
    top = argparse.ArgumentParser(prog='dusty')
    subs = top.add_subparsers(dest='command')
    return top, subs


def test_register_adds_a_cam_subcommand():
    top, subs = _core_like_parser()
    p = register(subs)
    assert 'cam' in subs.choices
    assert subs.choices['cam'] is p
    args = top.parse_args(['cam', 'firmware/cameras/n6cam', '--stage', '--no-bundle'])
    assert args.command == 'cam'
    assert callable(args.func)
    assert args.camera == Path('firmware/cameras/n6cam')
    assert args.stage and args.no_bundle and not args.public


def test_cam_carries_exactly_the_standalone_flags():
    top, subs = _core_like_parser()
    cam = register(subs)
    assert _options(cam) == _options(cli.build_parser())
    for flag in ('--public', '--lan', '--stage', '--stage-release', '--release-repo',
                 '--no-bundle', '--reset-config', '--blank', '--verify-blank', '--phone-json'):
        assert flag in _options(cam), flag


def test_plugin_module_is_what_the_entry_point_names():
    # pyproject.toml: [project.entry-points."dusty.plugins"] cam = "dusty_cam.plugin"
    text = (CLI / 'pyproject.toml').read_text()
    assert 'cam = "dusty_cam.plugin"' in text
    assert plugin.NAME == 'cam'
    assert callable(plugin.register)


def test_func_runs_the_command(tmp_path, monkeypatch, capsys):
    """--phone-json through the plugin's func, against a throwaway ~/.dusty."""
    (tmp_path / 'config.toml').write_text(
        '[server]\nhost = "127.0.0.1"\npublic_host = "hub.example.org"\npublic_port = 443\n')
    (tmp_path / 'secrets.toml').write_text(
        '[hotspot]\nssid = "PhoneHotspot"\npassword = "hunter22222"\n\n'
        '[sensorhub]\nblob_token = "BLOBTOK123"\n')
    monkeypatch.setattr(cli, 'DUSTY', tmp_path)
    monkeypatch.setenv('DUSTY_CAMERAS_DIR', str(REPO / 'firmware' / 'cameras'))
    top, subs = _core_like_parser()
    register(subs)
    args = top.parse_args(['cam', '--phone-json'])
    assert args.func(args) == 0
    doc = json.loads((tmp_path / 'dusty_phone.json').read_text())
    assert doc['server']['host'] == 'hub.example.org'
    assert {'id': 'xiaocam1'} in doc['cameras']
    assert len(doc['ble_key']) == 64


def _run(*argv, **env):
    e = dict(os.environ, PYTHONPATH=str(CLI), **env)
    return subprocess.run([sys.executable, '-m', 'dusty_cam', *argv],
                          env=e, capture_output=True, text=True)


def test_standalone_help_runs():
    p = _run('--help')
    assert p.returncode == 0, p.stderr
    assert p.stdout.startswith('usage: dusty-cam')
    assert '--stage-release' in p.stdout


def test_no_hub_dir_fails_before_writing(tmp_path):
    """No SENSORHUB_DIR and no [sensorhub] dir: a loud error, and the camera
    dir is untouched (no secrets.py written)."""
    dusty = tmp_path / 'dusty'
    dusty.mkdir()
    (dusty / 'config.toml').write_text('[server]\nhost = "127.0.0.1"\n')
    cam = tmp_path / 'cam'
    (cam / 'software' / 'app').mkdir(parents=True)
    (cam / 'camera.toml').write_text('manifest = 1\nid = "testcam"\nruntime = "micropython"\n')
    env = {k: v for k, v in os.environ.items() if k != 'SENSORHUB_DIR'}
    env.update(PYTHONPATH=str(CLI), DUSTY_DIR=str(dusty))
    p = subprocess.run([sys.executable, '-m', 'dusty_cam', str(cam), '--no-bundle'],
                       env=env, capture_output=True, text=True)
    assert p.returncode != 0
    assert 'SENSORHUB_DIR' in p.stderr
    assert not (cam / 'software' / 'app' / 'secrets.py').exists()


def test_hub_dir_from_config(tmp_path, monkeypatch):
    dusty = tmp_path / 'dusty'
    dusty.mkdir()
    (dusty / 'config.toml').write_text('[sensorhub]\ndir = "%s"\n' % (tmp_path / 'hub'))
    monkeypatch.delenv('SENSORHUB_DIR', raising=False)
    monkeypatch.setattr(cli, 'DUSTY', dusty)
    monkeypatch.setattr(cli, '_sensorhub', None)
    assert cli.sensorhub_dir() == tmp_path / 'hub'


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
