from hashlib import sha256
from io import BytesIO
from pathlib import Path
import shutil
import ssl
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).parents[1] / 'scripts'))
import ota_delivery as ota


BUILD = '2026120150'
ASSERT = ('assert(getprop("ro.product.device") == "crux" || getprop("ro.build.product") == "crux" '
          '|| abort("Wrong device"););\n')
SCRIPT = ASSERT + '''ifelse(is_mounted("/system"), unmount("/system"));
block_image_update("/dev/block/by-name/system", package_extract_file("system.transfer.list"), "system.new.dat.br", "system.patch.dat") ||
  abort("E1001: Failed to update system image.");
block_image_update("/dev/block/by-name/vendor", package_extract_file("vendor.transfer.list"), "vendor.new.dat.br", "vendor.patch.dat") ||
  abort("E2001: Failed to update vendor image.");
package_extract_file("boot.img", "/dev/block/bootdevice/by-name/boot");
assert(package_extract_file("dtbo.img", "/dev/block/bootdevice/by-name/dtbo"));
assert(package_extract_file("vbmeta.img", "/dev/block/bootdevice/by-name/vbmeta"));
'''


class ScriptTests(unittest.TestCase):
    def test_device_assert_full_writes_and_no_recovery_update(self):
        ota.verify_script(SCRIPT)
        variants = [
            SCRIPT.removeprefix(ASSERT),
            SCRIPT.replace('== "crux"', '== "cepheus"'),
            SCRIPT.replace('/by-name/vendor', '/by-name/userdata'),
            SCRIPT.replace('assert(package_extract_file("vbmeta', '(package_extract_file("vbmeta'),
            SCRIPT + 'format("ext4", "EMMC", "data");',
            SCRIPT + 'package_extract_file ("recovery.img", "/dev/block/bootdevice/by-name/recovery");',
        ]
        for script in variants:
            with self.subTest(script=script), self.assertRaises(ValueError):
                ota.verify_script(script)

    def test_private_scan_reports_rule_index_not_literal(self):
        class SmallReads(BytesIO):
            def read(self, size):
                return super().read(min(2, size))

        with self.assertRaisesRegex(ValueError, r'image contains forbidden text \(entries \[2\]\)') as error:
            ota.scan_stream(SmallReads(b'123secret456'), ('other', 'secret'), 'image')
        self.assertNotIn('secret', str(error.exception))


@unittest.skipUnless(shutil.which('openssl'), 'openssl is required for the whole-file signature')
class SignedOtaTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.cert, self.key = self.root / 'cert.pem', self.root / 'key.pem'
        subprocess.run(['openssl', 'req', '-new', '-newkey', 'rsa:2048', '-nodes', '-x509',
                        '-subj', '/CN=OTA test fixture/', '-days', '1',
                        '-keyout', str(self.key), '-out', str(self.cert)], capture_output=True, check=True)
        self.pin = sha256(ssl.PEM_cert_to_DER_cert(self.cert.read_text())).hexdigest()
        self.path = self.root / ota.ota_name(BUILD)

    def package(self, *, device='crux', build=BUILD, mutator=None):
        members = {member: b'content' if not member.endswith('.patch.dat') else b'' for member in ota.MEMBERS}
        members[ota.METADATA] = (f'ota-type=BLOCK\npre-device={device}\npost-build={ota.fingerprint(build)}\n'
                                 f'post-build-incremental={build}\n').encode()
        members[ota.CERTIFICATE] = self.cert.read_bytes()
        members[ota.SCRIPT] = SCRIPT
        if mutator:
            mutator(members)
        with ZipFile(self.path, 'w') as archive:
            for name, value in members.items():
                archive.writestr(name, value)
        content = self.path.read_bytes()[:-2]
        signature = subprocess.run(
            ['openssl', 'cms', '-sign', '-binary', '-outform', 'DER', '-signer', str(self.cert),
             '-inkey', str(self.key)], input=content, capture_output=True, check=True).stdout
        size = len(signature) + 6
        self.path.write_bytes(content + struct.pack('<H', size) + signature + struct.pack('<3H', size, 65535, size))

    def verify(self):
        return ota.verify_ota(self.path, BUILD, ota.fingerprint(BUILD))

    def test_ota_must_be_signed_by_the_pinned_certificate(self):
        self.package()
        with self.assertRaisesRegex(ValueError, 'pinned AOSP testkey'):
            self.verify()
        with patch.object(ota, 'TESTKEY_SHA256', self.pin):
            self.assertTrue(self.verify()['whole_file_signature_verified'])
            signed = self.path.read_bytes()
            # Change a header field without changing the ZIP member set or metadata.
            self.path.write_bytes(signed[:10] + bytes([signed[10] ^ 1]) + signed[11:])
            with self.assertRaisesRegex(ValueError, 'signature verification failed'):
                self.verify()

    def test_signed_metadata_must_match_device_and_build(self):
        with patch.object(ota, 'TESTKEY_SHA256', self.pin):
            for device, build in (('cepheus', BUILD), ('crux', '2026120151')):
                with self.subTest(device=device, build=build):
                    self.package(device=device, build=build)
                    with self.assertRaisesRegex(ValueError, 'metadata differs'):
                        self.verify()

    def test_signed_zip_with_unexpected_member_is_not_a_crux_ota(self):
        self.package(mutator=lambda members: members.update({'install-recovery.sh': b'bad'}))
        with patch.object(ota, 'TESTKEY_SHA256', self.pin), self.assertRaisesRegex(ValueError, 'member set'):
            self.verify()
