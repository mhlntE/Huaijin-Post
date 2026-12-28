"""V4-ICON-01: parse Windows icon resources without launching either executable."""

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import struct
import unittest


ROOT = Path(__file__).resolve().parents[1]
EXPECTED_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
LOAD_LIBRARY_AS_DATAFILE = 0x02
LOAD_LIBRARY_AS_IMAGE_RESOURCE = 0x20
RT_ICON = 3
RT_GROUP_ICON = 14
APP_ICON_ID = 1
ICON_HEADER = struct.Struct("<HHH")
GROUP_ENTRY = struct.Struct("<BBBBHHIH")
FILE_ENTRY = struct.Struct("<BBBBHHII")


def size_of(entry):
    return entry[0] or 256, entry[1] or 256


def win32():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LoadLibraryExW.argtypes = (wintypes.LPCWSTR, wintypes.HANDLE, wintypes.DWORD)
    kernel.LoadLibraryExW.restype = wintypes.HMODULE
    kernel.FreeLibrary.argtypes = (wintypes.HMODULE,)
    kernel.FreeLibrary.restype = wintypes.BOOL
    kernel.FindResourceW.argtypes = (wintypes.HMODULE, ctypes.c_void_p, ctypes.c_void_p)
    kernel.FindResourceW.restype = ctypes.c_void_p
    kernel.SizeofResource.argtypes = (wintypes.HMODULE, ctypes.c_void_p)
    kernel.SizeofResource.restype = wintypes.DWORD
    kernel.LoadResource.argtypes = (wintypes.HMODULE, ctypes.c_void_p)
    kernel.LoadResource.restype = wintypes.HANDLE
    kernel.LockResource.argtypes = (wintypes.HANDLE,)
    kernel.LockResource.restype = ctypes.c_void_p
    return kernel


@unittest.skipUnless(os.name == "nt", "Win32 resource verification")
class IconTests(unittest.TestCase):
    def setUp(self):
        self.kernel = win32()
        modern = Path(os.environ.get("HJPOST_TEST_EXE") or ROOT / ".local" / "v41" / "build" / "hjpost.exe")
        legacy = Path(os.environ.get("HJPOST_TEST_LEGACY_EXE") or modern.with_name("huaijin-post.exe"))
        self.executables = (modern, legacy)

    def resource(self, module, kind, identifier):
        handle = self.kernel.FindResourceW(module, identifier, kind)
        self.assertTrue(handle, f"missing resource type {kind}, ID {identifier} (Win32 error {ctypes.get_last_error()})")
        size = self.kernel.SizeofResource(module, handle)
        self.assertGreater(size, 0)
        loaded = self.kernel.LoadResource(module, handle)
        self.assertTrue(loaded)
        data = self.kernel.LockResource(loaded)
        self.assertTrue(data)
        return ctypes.string_at(data, size)

    def directory(self, data, entry):
        self.assertGreaterEqual(len(data), ICON_HEADER.size)
        reserved, kind, count = ICON_HEADER.unpack_from(data)
        self.assertEqual((reserved, kind), (0, 1))
        self.assertEqual(count, len(EXPECTED_SIZES))
        directory_end = ICON_HEADER.size + count * entry.size
        self.assertGreaterEqual(len(data), directory_end)
        entries = list(entry.iter_unpack(data[ICON_HEADER.size:directory_end]))
        self.assertEqual(sorted(map(size_of, entries)), [(size, size) for size in EXPECTED_SIZES])
        return entries, directory_end

    def embedded_icons(self, path):
        self.assertTrue(path.is_file(), f"executable missing: {path}")
        module = self.kernel.LoadLibraryExW(str(path.resolve()), None,
                                            LOAD_LIBRARY_AS_DATAFILE | LOAD_LIBRARY_AS_IMAGE_RESOURCE)
        self.assertTrue(module, f"cannot map executable resources (Win32 error {ctypes.get_last_error()})")
        self.addCleanup(self.kernel.FreeLibrary, module)
        group = self.resource(module, RT_GROUP_ICON, APP_ICON_ID)
        entries, directory_end = self.directory(group, GROUP_ENTRY)
        self.assertEqual(len(group), directory_end)
        self.assertEqual(len({entry[-1] for entry in entries}), len(entries))
        icons = {}
        for entry in entries:
            declared, identifier = entry[-2:]
            image = self.resource(module, RT_ICON, identifier)
            self.assertEqual(len(image), declared)
            icons[size_of(entry)] = image
        return icons

    def test_both_programs_embed_all_icon_sizes(self):
        for executable in self.executables:
            with self.subTest(executable=executable.name):
                self.embedded_icons(executable)

    def test_embedded_images_match_delivered_ico(self):
        source = Path(os.environ.get("HJPOST_TEST_ICON") or ROOT / "assets" / "hjpost.ico")
        data = source.read_bytes()
        entries, directory_end = self.directory(data, FILE_ENTRY)
        images = {}
        for entry in entries:
            length, offset = entry[-2:]
            self.assertGreater(length, 0)
            self.assertGreaterEqual(offset, directory_end)
            self.assertLessEqual(offset + length, len(data))
            images[size_of(entry)] = data[offset:offset + length]
        for executable in self.executables:
            with self.subTest(executable=executable.name):
                embedded = self.embedded_icons(executable)
                for size, image in images.items():
                    self.assertTrue(embedded[size] == image, f"embedded icon differs from ICO at {size[0]} px")


if __name__ == "__main__":
    unittest.main()
