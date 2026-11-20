"""Final-review contracts at the existing LSP and tool-service boundaries."""

import io
import os
import signal

import pytest

from salt_lsp.project import ProjectContext
from salt_lsp.tools import ToolService
from test_projects import clients  # pylint: disable=unused-import
from test_formatting import format_document
from test_tools import executable
from test_state_call_assistance import complete, labels, settings
from test_custom_exports import definition
from test_jinja_call_assistance import change


@pytest.mark.parametrize(
    "source,end", [("a: 1\rb: 😀\r", (2, 0)), ("a: 1\rb: 😀", (1, 5))]
)
def test_cr_only_formatting_replaces_the_entire_buffer(
    tmp_path, clients, source, end
):
    binary = executable(
        tmp_path / "yamlfmt",
        "import sys\nprint('yamlfmt 0.21.0 (fixture)' if '-version' in sys.argv else 'formatted: true')\n",
    )
    configuration = settings(tmp_path)
    configuration["tools"] = [
        {"projectRoot": str(tmp_path), "name": "yamlfmt", "executable": binary}
    ]
    client = clients(tmp_path, settings=configuration)
    path = tmp_path / "a.sls"
    client.open(path, source)
    params = {"uri": path.as_uri(), "tool": "yamlfmt"}
    status = client.request("salt/toolStatus", params)
    client.request(
        "salt/authorizeTool",
        {**params, "token": status["token"], "action": "allow"},
    )
    assert format_document(client, path) == [
        {
            "range": {
                "start": {"line": 0, "character": 0},
                "end": {"line": end[0], "character": end[1]},
            },
            "newText": "formatted: true\n",
        }
    ]


def test_unsaved_sources_share_the_discovery_file_budget(tmp_path, clients):
    directory = tmp_path / "_states"
    directory.mkdir()
    for index in range(2048):
        (directory / f"empty{index:04}.py").write_text("")
    client = clients(tmp_path, settings=settings(tmp_path))
    client.open(directory / "overflow.py", "def leaked(name): pass\n")
    path = tmp_path / "a.sls"
    client.open(path, "x:\n  overflow.\n")
    assert not labels(complete(client, path, 1, 11))


def test_unc_file_uri_selects_the_same_project_and_features(tmp_path, clients):
    client = clients(tmp_path, settings=settings(tmp_path))
    path = tmp_path / "unicode space é.sls"
    uri = path.as_uri().replace("file:///tmp/", "file://tmp/", 1)
    client.notify(
        "textDocument/didOpen",
        {
            "textDocument": {
                "uri": uri,
                "languageId": "sls",
                "version": 1,
                "text": "example:\n  file.managed: []\n",
            }
        },
    )
    assert client.request(
        "salt/projectContext", {"uri": uri}
    ) == client.context(path)
    symbols = client.request(
        "textDocument/documentSymbol", {"textDocument": {"uri": uri}}
    )
    assert symbols[0]["name"] == "example"


def test_custom_directory_symlinks_require_configured_source_containment(
    tmp_path, clients
):
    states = tmp_path / "states"
    states.mkdir()
    outside = tmp_path / "not-a-source"
    outside.mkdir()
    (outside / "leak.py").write_text("def unintended(name): pass\n")
    (states / "_modules").symlink_to(outside, target_is_directory=True)
    configuration = {
        "projects": [
            {
                "root": str(tmp_path),
                "profiles": {"default": {"stateRoots": ["states"]}},
            }
        ]
    }
    client = clients(tmp_path, settings=configuration)
    path = states / "a.sls"
    client.open(path, "{{ salt.leak. }}\n")
    assert not labels(complete(client, path, 0, 13))
    configuration["projects"][0]["profiles"]["default"]["moduleDirs"] = [
        "not-a-source"
    ]
    client.notify(
        "workspace/didChangeConfiguration",
        {"settings": {"salt": configuration}},
    )
    assert labels(complete(client, path, 0, 13)) == {"unintended"}


@pytest.mark.parametrize(
    "prefix,suffix",
    [
        ("{# ", " #}"),
        ("{# comment\n", "\n#}"),
        ("{% raw %}", "{% endraw %}"),
        ("{% raw %}\n", "\n{% endraw %}"),
        ("{% raw %}\n", ""),
    ],
)
def test_nonexecuting_template_text_has_no_reference_assistance(
    tmp_path, clients, prefix, suffix
):
    (tmp_path / "ghost.jinja").write_text("")
    client = clients(tmp_path, settings=settings(tmp_path))
    path = tmp_path / "a.sls"
    client.open(path, prefix + "{% include 'ghost.jinja' %}" + suffix)
    line = prefix.count("\n")
    column = len(prefix.rsplit("\n", 1)[-1]) + 17
    assert definition(client, path, line, column) is None
    completion = complete(client, path, line, column)
    assert completion is None or not labels(completion)
    change(client, path, "é😀 {% include 'ghost.jinja' %}\n")
    assert (
        definition(client, path, 0, 20)[0]["uri"]
        == (tmp_path / "ghost.jinja").as_uri()
    )
    result = complete(client, path, 0, 20)
    assert result["items"][0]["textEdit"]["range"] == {
        "start": {"line": 0, "character": 16},
        "end": {"line": 0, "character": 27},
    }


@pytest.mark.parametrize("rules", [False, True])
def test_selection_rejects_file_replaced_by_fifo_before_open(
    tmp_path, monkeypatch, rules
):
    binary = executable(
        tmp_path / "salt-lint", "raise RuntimeError('must not execute')\n"
    )
    rule_dir = tmp_path / "rules"
    rule_dir.mkdir()
    target = rule_dir / "rule.py" if rules else tmp_path / "config.yaml"
    target.write_text("# regular file\n")
    service = ToolService(
        lambda _: ProjectContext(tmp_path), lambda: [tmp_path]
    )
    entry = {
        "projectRoot": str(tmp_path),
        "name": "salt-lint",
        "executable": binary,
    }
    entry.update(
        {"ruleDirs": [str(rule_dir)]} if rules else {"config": str(target)}
    )
    assert service.configure([entry]) == []
    replaced = False

    def race(open_file):
        def wrapped(path, *args, **kwargs):
            nonlocal replaced
            if path == target and not replaced:
                target.unlink()
                os.mkfifo(target)
                replaced = True
            return open_file(path, *args, **kwargs)

        return wrapped

    monkeypatch.setattr(io, "open", race(io.open))
    monkeypatch.setattr(os, "open", race(os.open))

    def blocked(*_):
        raise AssertionError("file selection blocked on a swapped FIFO")

    previous = signal.signal(signal.SIGALRM, blocked)
    try:
        signal.setitimer(signal.ITIMER_REAL, 2)
        status = service.inspect((tmp_path / "a.sls").as_uri(), "salt-lint")
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
    assert replaced
    assert status["status"] == "invalid-config"
    assert "token" not in status
