"""Spotting a SecuROM-wrapped exe by its PE section names, on synthetic PEs."""
import pytest

from discfix import fake_pe

from installer import protection


def test_a_plain_pe_lists_its_sections():
    head = fake_pe((".text", ".rdata"))
    assert protection.section_names(head) == [".text", ".rdata"]
    assert not protection.is_securom(head)


def test_securom_sections_are_spotted():
    assert protection.is_securom(fake_pe((".text", ".cms_t", ".cms_d")))
    assert protection.is_securom(fake_pe((".cms_d",)))


@pytest.mark.parametrize("head", [
    b"", b"MZ", b"hello" * 100,
    fake_pe((".text", ".cms_t"))[:0x90],          # the header cut off
])
def test_not_a_pe_is_empty(head):
    assert protection.section_names(head) == []
    assert not protection.is_securom(head)


def test_file_is_securom_reads_the_head(tmp_path):
    wrapped = tmp_path / "wrapped.exe"
    wrapped.write_bytes(fake_pe((".text", ".cms_t", ".cms_d"), 8192))
    plain = tmp_path / "plain.exe"
    plain.write_bytes(fake_pe((".text",), 8192))
    assert protection.file_is_securom(wrapped)
    assert not protection.file_is_securom(plain)
    assert not protection.file_is_securom(tmp_path / "missing.exe")
