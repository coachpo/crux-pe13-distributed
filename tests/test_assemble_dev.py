import gzip
import struct
import sys
import tempfile
import unittest
from pathlib import Path
import zipfile
import shutil
import subprocess

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import assemble_dev


def avb_image(path, algorithm=1, partition=b"recovery"):
    salt = b"\x01" * 32
    digest = b"\x02" * 32
    name = partition
    body = struct.pack(">Q", 4096) + b"sha256".ljust(32, b"\0")
    body += struct.pack(">IIII", len(name), len(salt), len(digest), 0) + b"\0" * 60
    body += name + salt + digest
    hash_descriptor = struct.pack(">QQ", 2, len(body)) + body
    key = b"com.android.build." + partition + b".fingerprint"
    value = b"Xiaomi/crux/crux:13/TQ3A.230901.001.B1/2026101105:userdebug/test-keys"
    property_body = struct.pack(">QQ", len(key), len(value)) + key + b"\0" + value
    property_descriptor = struct.pack(">QQ", 0, len(property_body)) + property_body
    descriptors = hash_descriptor + property_descriptor
    header = bytearray(256)
    header[0:4] = b"AVB0"
    struct.pack_into(">II", header, 4, 1, 0)
    struct.pack_into(">QQ", header, 12, 0, len(descriptors))
    struct.pack_into(">I", header, 28, algorithm)
    struct.pack_into(">QQ", header, 96, 0, len(descriptors))
    struct.pack_into(">Q", header, 112, 1)
    header[128:128 + 13] = b"avbtool 1.2.0"
    vbmeta = bytes(header) + descriptors
    original = 4096
    footer = b"AVBf" + struct.pack(">II", 1, 0)
    footer += struct.pack(">QQQ", original, original, len(vbmeta)) + b"\0" * 28
    data = b"\0" * original + vbmeta
    data = data.ljust(original + len(vbmeta) + 128, b"\0") + footer
    path.write_bytes(data)
    return value.decode()


def boot_image(path, ramdisk):
    page = 4096
    kernel = b"K" * 100
    header = bytearray(1648)
    header[0:8] = b"ANDROID!"
    struct.pack_into("<II", header, 8, len(kernel), 0x8000)
    struct.pack_into("<II", header, 16, len(ramdisk), 0x1000000)
    struct.pack_into("<II", header, 24, 0, 0)
    struct.pack_into("<I", header, 36, page)
    struct.pack_into("<II", header, 40, 1, 13)
    struct.pack_into("<I", header, 1632, 0)
    struct.pack_into("<Q", header, 1636, 0)
    struct.pack_into("<I", header, 1644, 1648)
    data = bytes(header).ljust(page, b"\0") + kernel.ljust(align(len(kernel), page), b"\0")
    data += ramdisk
    data = data.ljust(align(len(data), page), b"\0")
    path.write_bytes(data)
    return data


def align(value, page):
    return (value + page - 1) // page * page


def cpio_archive(names):
    entries = []
    for name in names:
        encoded = name.encode() + b"\0"
        fields = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, len(encoded), 0]
        entry = b"070701" + b"".join(b"%08x" % field for field in fields) + encoded
        entries.append(entry.ljust(align(len(entry), 4), b"\0"))
    return b"".join(entries)


class AssembleDevTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def test_assembly_rejects_missing_admitted_ota(self):
        with self.assertRaisesRegex(ValueError, "Missing admitted OTA build input"):
            assemble_dev.verify_build({'out_root': str(self.root), 'build_number': '2026111201'}, {}, {})

    def test_avb_hash_footer_and_property_descriptors(self):
        image = self.root / "recovery.img"
        expected = avb_image(image)
        report = assemble_dev.parse_avb(image)
        self.assertEqual(report["footer_version"], [1, 0])
        self.assertEqual(report["algorithm_name"], "SHA256_RSA2048")
        self.assertEqual(report["hash_descriptors"][0]["partition_name"], "recovery")
        self.assertEqual(report["hash_descriptors"][0]["hash_algorithm"], "sha256")
        self.assertEqual(report["properties"]["com.android.build.recovery.fingerprint"], expected)

    def test_missing_avb_footer_is_refused(self):
        image = self.root / "plain.img"
        image.write_bytes(b"\0" * 4096)
        with self.assertRaises(ValueError):
            assemble_dev.parse_avb(image)

    def test_android_v1_header_and_ramdisk_placement(self):
        ramdisk = gzip.compress(cpio_archive(["debug_ramdisk", "dev"]))
        image = self.root / "boot.img"
        data = boot_image(image, ramdisk)
        header = assemble_dev.parse_android_boot(image)
        self.assertEqual(header["header_version"], 1)
        self.assertEqual(header["header_size"], 1648)
        self.assertEqual(header["ramdisk_size"], len(ramdisk))
        self.assertTrue(header["ramdisk_gzip"])
        self.assertEqual(header["expected_image_size"], len(data))

    def test_cpio_mount_points(self):
        ramdisk = self.root / "ramdisk.img"
        ramdisk.write_bytes(gzip.compress(cpio_archive(["debug_ramdisk", "dev", "metadata", "mnt",
                                                         "proc", "second_stage_resources", "sys"])))
        entries = assemble_dev.cpio_entries_from_bytes(ramdisk.read_bytes())
        for name in assemble_dev.MOUNT_POINTS:
            self.assertIn(name, entries)

    def test_recovery_ramdisk_is_read_from_v1_image(self):
        recovery = self.root / "recovery.img"
        ramdisk = gzip.compress(cpio_archive(["init", "prop.default", "system/etc/recovery.fstab", "TRAILER!!!"]))
        boot_image(recovery, ramdisk)
        header = assemble_dev.parse_android_boot(recovery)
        extracted = assemble_dev.image_ramdisk(recovery, header)
        self.assertIn("system/etc/recovery.fstab", assemble_dev.cpio_entries_from_bytes(extracted))
        self.assertEqual(extracted, ramdisk)

    @unittest.skipUnless(shutil.which("brotli"), "brotli is required for the transfer-list check")
    def test_ota_blocks_must_match_the_inspected_ext4_image(self):
        raw = self.root / "system.img"
        raw.write_bytes(b"a" * 4096 + b"b" * 4096)
        payload = self.root / "ota.zip"
        for actual, digest_matches in ((b"b" * 4096, True), (b"x" * 4096, False)):
            with self.subTest(matches=digest_matches), tempfile.TemporaryDirectory(dir=self.root) as scratch:
                brotli = subprocess.run(["brotli", "-c"], input=actual, capture_output=True, check=True).stdout
                with zipfile.ZipFile(payload, "w") as archive:
                    archive.writestr("system.transfer.list", "4\n1\n0\n0\nerase 2,0,1\nnew 2,1,2\n")
                    archive.writestr("system.new.dat.br", brotli)
                with zipfile.ZipFile(payload) as archive:
                    if digest_matches:
                        assemble_dev.verify_block_data(archive, "system", raw, Path(scratch))
                    else:
                        with self.assertRaisesRegex(ValueError, "blocks differ from target-files"):
                            assemble_dev.verify_block_data(archive, "system", raw, Path(scratch))
