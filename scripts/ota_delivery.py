"""The Crux full, non-A/B OTA delivery and partition-write contract."""
from __future__ import annotations

import hashlib
from pathlib import Path
import re
import shutil
import ssl
import struct
import subprocess
import tempfile
import zipfile


PRODUCT = 'aosp_crux'
BUILD_ID = 'TQ3A.230901.001.B1'
GOALS = ('otapackage',)
BLOCK_PARTITIONS = ('system', 'vendor')
BOOT_MEMBERS = ('boot.img', 'dtbo.img', 'recovery.img', 'vbmeta.img')
METADATA = 'META-INF/com/android/metadata'
CERTIFICATE = 'META-INF/com/android/otacert'
SCRIPT = 'META-INF/com/google/android/updater-script'
UPDATER = 'META-INF/com/google/android/update-binary'
TESTKEY_SHA256 = 'a40da80a59d170caa950cf15c18c454d47a39b26989d8b640ecd745ba71bf5dc'
RELEASE_LIMIT = 2 * 1024**3
MEMBERS = {
    METADATA, METADATA + '.pb', CERTIFICATE, SCRIPT, UPDATER, *BOOT_MEMBERS,
    *(f'{p}.{suffix}' for p in BLOCK_PARTITIONS
      for suffix in ('transfer.list', 'new.dat.br', 'patch.dat')),
}


def ota_name(build):
    return f'{PRODUCT}-ota-{build}.zip'


def target_files_path(product, build):
    return product / 'obj/PACKAGING/target_files_intermediates' / f'{PRODUCT}-target_files-{build}.zip'


def fingerprint(build):
    return f'Xiaomi/crux/crux:13/{BUILD_ID}/{build}:userdebug/test-keys'


def properties(text):
    result = {}
    for line in text.splitlines():
        if line and not line.startswith('#') and '=' in line:
            key, value = line.split('=', 1)
            if key in result:
                raise ValueError(f'Duplicate property: {key}')
            result[key] = value
    return result


def verify_script(script):
    # The full AOSP Edify script has no firmware or userdata commands. Restrict
    # callable functions as well as literal paths so an unrecognized write
    # cannot hide behind an otherwise correct update of the five partitions.
    assertion = (r'assert\(getprop\("ro\.product\.device"\) == "crux" \|\| '
                 r'getprop\("ro\.build\.product"\) == "crux" \|\| abort\(')
    if not re.match(assertion, script):
        raise ValueError('OTA does not start with the Crux device assertion')
    tokens = re.findall(r'"(?:\\.|[^"\\])*"|[a-z_][a-z_0-9]*(?=\s*\()', script)
    calls = [t for t in tokens if not t.startswith('"')]
    if set(calls) - {
        'assert', 'getprop', 'abort', 'ui_print', 'ifelse', 'is_mounted', 'unmount',
        'show_progress', 'block_image_update', 'package_extract_file', 'set_progress',
    }:
        raise ValueError('OTA updater-script has an unrecognized function')
    block = [f'block_image_update("/dev/block/by-name/{p}", '
             f'package_extract_file("{p}.transfer.list"), "{p}.new.dat.br", "{p}.patch.dat")'
             for p in BLOCK_PARTITIONS]
    extract = [f'package_extract_file("{p}.img", "/dev/block/bootdevice/by-name/{p}")'
               for p in ('boot', 'dtbo', 'vbmeta')]
    if (calls.count('block_image_update') != len(block)
            or calls.count('package_extract_file') != len(extract) + len(block)
            or any(script.count(command) != 1 for command in block + extract)
            or any(script.count('assert(' + command + ');') != 1 for command in extract[1:])
            or re.findall(r'"(/[^"]*)"', script) != [
                '/system', '/system', '/dev/block/by-name/system', '/dev/block/by-name/vendor',
                '/dev/block/bootdevice/by-name/boot', '/dev/block/bootdevice/by-name/dtbo',
                '/dev/block/bootdevice/by-name/vbmeta',
            ]):
        raise ValueError('OTA updater-script does not match the official partition write contract')


def verify_whole_file_signature(path, certificate):
    """Check the detached signapk CMS over the ZIP through EOCD, excluding its comment length."""
    size = path.stat().st_size
    with path.open('rb') as image:
        if size < 28:
            raise ValueError('Missing signapk OTA signature')
        image.seek(-6, 2)
        signature_size, marker, comment_size = struct.unpack('<3H', image.read(6))
        if marker != 0xffff or not 6 < signature_size <= comment_size <= size - 22:
            raise ValueError('Invalid signapk OTA signature footer')
        image.seek(-(comment_size + 22), 2)
        eocd = image.read()
        if (eocd[:4] != b'PK\x05\x06' or b'PK\x05\x06' in eocd[4:]
                or int.from_bytes(eocd[20:22], 'little') != comment_size):
            raise ValueError('Invalid signed OTA ZIP end record')
        with tempfile.TemporaryDirectory(prefix='crux-ota-signature-') as temporary:
            directory = Path(temporary)
            signature = directory / 'signature.der'
            signer = directory / 'signer.pem'
            signature.write_bytes(eocd[-signature_size:-6])
            image.seek(0)
            remaining = size - comment_size - 2
            with subprocess.Popen(
                ['openssl', 'cms', '-verify', '-binary', '-inform', 'DER', '-in', str(signature),
                 '-content', '/dev/stdin', '-noverify', '-signer', str(signer), '-out', '/dev/null'],
                stdin=subprocess.PIPE, stderr=subprocess.DEVNULL,
            ) as verifier:
                try:
                    while remaining:
                        chunk = image.read(min(remaining, 4 << 20))
                        if not chunk:
                            raise ValueError('Truncated signed OTA')
                        verifier.stdin.write(chunk)
                        remaining -= len(chunk)
                    verifier.stdin.close()
                except BrokenPipeError:
                    pass
                if verifier.wait() or remaining or not signer.is_file():
                    raise ValueError('OTA whole-file signature verification failed')
            signer_text = signer.read_text()
    if (signer_text.count('-----BEGIN CERTIFICATE-----') != 1
            or ssl.PEM_cert_to_DER_cert(signer_text) != certificate):
        raise ValueError('OTA whole-file signer differs from otacert')


def verify_ota(path, build, expected_fingerprint):
    path = Path(path)
    if not 0 < path.stat().st_size < RELEASE_LIMIT:
        raise ValueError('OTA is empty or exceeds the Release asset size limit')
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        if len(members) != len(MEMBERS) or {m.filename for m in members} != MEMBERS:
            raise ValueError('OTA member set differs from a full Crux non-A/B OTA')
        for member in members:
            if (member.file_size == 0) != member.filename.endswith('.patch.dat'):
                raise ValueError(f'Unexpected OTA member size: {member.filename}')
        metadata = properties(archive.read(METADATA).decode())
        for key, value in {
            'ota-type': 'BLOCK', 'pre-device': 'crux', 'post-build': expected_fingerprint,
            'post-build-incremental': build,
        }.items():
            if metadata.get(key) != value:
                raise ValueError(f'OTA metadata differs: {key}')
        if 'pre-build' in metadata or 'pre-build-incremental' in metadata:
            raise ValueError('Expected a full OTA, not an incremental package')
        verify_script(archive.read(SCRIPT).decode())
        certificate = ssl.PEM_cert_to_DER_cert(archive.read(CERTIFICATE).decode())
        if hashlib.sha256(certificate).hexdigest() != TESTKEY_SHA256:
            raise ValueError('OTA certificate is not the pinned AOSP testkey')
    verify_whole_file_signature(path, certificate)
    return {'pre_device': 'crux', 'post_build': expected_fingerprint,
            'certificate_sha256': TESTKEY_SHA256, 'whole_file_signature_verified': True,
            'writes': ['system', 'vendor', 'boot', 'dtbo', 'vbmeta']}


def scan_stream(stream, patterns, description):
    if not patterns:
        return
    encoded = tuple(text.encode() for text in patterns)
    trailing = max(map(len, encoded)) - 1
    window = b''
    while chunk := stream.read(4 << 20):
        window += chunk
        findings = [index for index, pattern in enumerate(encoded, 1) if pattern in window]
        if findings:
            raise ValueError(f'{description} contains forbidden text (entries {findings})')
        window = window[-trailing:] if trailing else b''


def extract_member(archive, name, directory):
    path = directory / Path(name).name
    with archive.open(name) as source, path.open('xb') as destination:
        shutil.copyfileobj(source, destination, 4 << 20)
    return path
