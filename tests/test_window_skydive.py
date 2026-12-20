"""Exercise the packaged app boundary without ever asking Windows to launch an application."""
import ctypes as ct

import pytest

from freehand import window_skydive as skydive


class FakeShell:
    apartment = 0
    lookup = 0
    item = 123
    accepted = True

    def __init__(self):
        self.calls = []

    def CoInitializeEx(self, reserved, mode):
        assert reserved is None and mode == 2
        self.calls.append("init")
        return self.apartment

    def SHParseDisplayName(self, entry, context, item, flags, attributes):
        assert entry == r"shell:AppsFolder\OpenAI.Codex_2p2nqsd0c76g0!Skydive"
        assert context is attributes is None and flags == 0
        self.calls.append("resolve")
        if self.lookup == 0:
            ct.cast(item, ct.POINTER(ct.c_void_p))[0] = self.item
        return self.lookup

    def ShellExecuteExW(self, request):
        info = ct.cast(request, ct.POINTER(skydive._ShellExecuteInfo)).contents
        assert info.cbSize == ct.sizeof(info)
        assert info.lpIDList == self.item and info.lpVerb == "open"
        assert info.lpFile is info.lpParameters is info.lpDirectory is info.lpClass is None
        assert info.fMask == 0x000C | 0x0100 | 0x0400 and info.nShow == 1
        self.calls.append("open")
        if isinstance(self.accepted, Exception):
            raise self.accepted
        return self.accepted

    def CoTaskMemFree(self, item):
        assert item.value == self.item
        self.calls.append("free")

    def CoUninitialize(self):
        self.calls.append("uninit")


@pytest.fixture()
def shell(monkeypatch):
    fake = FakeShell()
    monkeypatch.setattr(skydive, "_libraries", lambda: (fake, fake))
    monkeypatch.setattr(skydive, "_WINDOWS", True)
    return fake


def test_probe_never_activates_and_launch_resolves_again(shell):
    shell.apartment = 1  # S_FALSE still requires a matching CoUninitialize.
    assert skydive.available()
    assert shell.calls == ["init", "resolve", "free", "uninit"]
    shell.calls.clear()
    shell.lookup = -1  # The package was removed since the panel opened.
    assert not skydive.launch()
    assert shell.calls == ["init", "resolve", "uninit"]


@pytest.mark.parametrize("result", [True, False, OSError("native detail")])
def test_only_the_exact_shell_item_is_activated_and_released(shell, result):
    shell.accepted = result
    assert skydive.launch() is (result is True)
    assert shell.calls == ["init", "resolve", "open", "free", "uninit"]


def test_missing_item_or_incompatible_apartment_never_activates(shell):
    shell.item = None
    assert not skydive.available() and not skydive.launch()
    assert shell.calls == ["init", "resolve", "uninit"] * 2
    shell.calls.clear()
    shell.apartment = -1
    assert not skydive.launch()
    assert shell.calls == ["init"]


def test_other_platforms_do_not_load_windows_libraries(monkeypatch):
    monkeypatch.setattr(skydive, "_WINDOWS", False)
    monkeypatch.setattr(skydive, "_libraries", lambda: pytest.fail("unexpected native call"))
    assert not skydive.available() and not skydive.launch()
