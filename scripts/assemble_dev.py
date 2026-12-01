#!/usr/bin/env python3
"""Verify the standard OTA produced by the admitted Android build graph."""
from __future__ import annotations

import gzip
import io
import json
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import zipfile

import image_inventory
import ota_delivery
import verify_properties
import worker

MOUNT_POINTS = ("debug_ramdisk", "dev", "metadata", "mnt", "proc", "second_stage_resources", "sys")
AVB_ALGORITHMS = {0: "NONE", 1: "SHA256_RSA2048", 2: "SHA256_RSA4096", 3: "SHA256_RSA8192"}
FINGERPRINT_PROPERTY = {"boot": "com.android.build.boot.fingerprint",
                        "recovery": "com.android.build.recovery.fingerprint"}


def u32be(data, offset):
    return struct.unpack_from(">I", data, offset)[0]


def u64be(data, offset):
    return struct.unpack_from(">Q", data, offset)[0]


def u32le(data, offset):
    return struct.unpack_from("<I", data, offset)[0]


def u64le(data, offset):
    return struct.unpack_from("<Q", data, offset)[0]


def align(value, page):
    return (value + page - 1) // page * page


def parse_avb(image):
    """Structural `avbtool info_image` equivalent for a hash-footered image."""
    data = Path(image).read_bytes()
    if len(data) < 64 or data[-64:-60] != b"AVBf":
        raise ValueError("missing AVB footer: " + str(image))
    footer = data[-64:]
    major, minor = struct.unpack_from(">II", footer, 4)
    original, vbmeta_offset, vbmeta_size = struct.unpack_from(">QQQ", footer, 12)
    if vbmeta_offset + vbmeta_size > len(data):
        raise ValueError("AVB vbmeta lies outside the image: " + str(image))
    vbmeta = data[vbmeta_offset:vbmeta_offset + vbmeta_size]
    if vbmeta[:4] != b"AVB0":
        raise ValueError("missing AVB0 vbmeta header: " + str(image))
    auth_size, aux_size = u64be(vbmeta, 12), u64be(vbmeta, 20)
    algorithm = u32be(vbmeta, 28)
    rollback = u64be(vbmeta, 112)
    release = vbmeta[128:176].rstrip(b"\0").decode(errors="replace")
    desc_offset, desc_size = u64be(vbmeta, 96), u64be(vbmeta, 104)
    aux_start = 256 + auth_size
    if aux_start + desc_offset + desc_size > len(vbmeta):
        raise ValueError("AVB descriptor block lies outside vbmeta: " + str(image))
    descriptors = vbmeta[aux_start + desc_offset:aux_start + desc_offset + desc_size]
    hashes, props = [], {}
    offset = 0
    while offset + 16 <= len(descriptors):
        tag, length = u64be(descriptors, offset), u64be(descriptors, offset + 8)
        if offset + 16 + length > len(descriptors):
            raise ValueError("AVB descriptor length exceeds its block: " + str(image))
        body = descriptors[offset + 16:offset + 16 + length]
        if tag == 2 and len(body) >= 116:
            image_size = u64be(body, 0)
            hash_algorithm = body[8:40].rstrip(b"\0").decode()
            name_len, salt_len, digest_len, flags = struct.unpack_from(">IIII", body, 40)
            name = body[116:116 + name_len].decode()
            salt = body[116 + name_len:116 + name_len + salt_len]
            digest = body[116 + name_len + salt_len:116 + name_len + salt_len + digest_len]
            hashes.append({"image_size": image_size, "hash_algorithm": hash_algorithm,
                           "partition_name": name, "salt_len": salt_len,
                           "salt_hex": salt.hex(), "digest_len": digest_len,
                           "digest_hex": digest.hex(), "flags": flags})
        elif tag == 0 and len(body) >= 16:
            key_len, value_len = u64be(body, 0), u64be(body, 8)
            key = body[16:16 + key_len].decode(errors="replace")
            start = 16 + key_len
            if body[start:start + 1] == b"\x00":
                start += 1
            value = body[start:start + value_len].decode(errors="replace")
            props[key] = value
        offset += 16 + length
    return {"footer_version": [major, minor], "original_image_size": original,
            "vbmeta_offset": vbmeta_offset, "vbmeta_size": vbmeta_size,
            "authentication_block_size": auth_size, "auxiliary_block_size": aux_size,
            "algorithm": algorithm, "algorithm_name": AVB_ALGORITHMS.get(algorithm, str(algorithm)),
            "rollback_index": rollback, "release_string": release,
            "hash_descriptors": hashes, "properties": props}


def parse_android_boot(image):
    """Parse the Android v1 boot/recovery header and its ramdisk placement."""
    data = Path(image).read_bytes()
    if data[:8] != b"ANDROID!":
        raise ValueError("missing ANDROID boot magic: " + str(image))
    kernel_size, ramdisk_size = u32le(data, 8), u32le(data, 16)
    second_size, page_size = u32le(data, 24), u32le(data, 36)
    header_version, os_version = u32le(data, 40), u32le(data, 44)
    if page_size <= 0 or page_size & (page_size - 1):
        raise ValueError("invalid boot page size: " + str(image))
    header_size = u32le(data, 1644) if header_version >= 1 else 1632
    recovery_dtbo_size = u32le(data, 1632) if header_version >= 1 else 0
    recovery_dtbo_offset = u64le(data, 1636) if header_version >= 1 else 0
    ramdisk_offset = page_size + align(kernel_size, page_size)
    if ramdisk_offset + ramdisk_size > len(data):
        raise ValueError("ramdisk lies outside the image: " + str(image))
    expected = align(page_size + align(kernel_size, page_size) + ramdisk_size
                     + second_size + recovery_dtbo_size, page_size)
    return {"header_version": header_version, "header_size": header_size,
            "os_version": os_version, "page_size": page_size,
            "kernel_size": kernel_size, "ramdisk_size": ramdisk_size,
            "second_size": second_size, "recovery_dtbo_size": recovery_dtbo_size,
            "recovery_dtbo_offset": recovery_dtbo_offset,
            "ramdisk_offset": ramdisk_offset,
            "ramdisk_gzip": data[ramdisk_offset:ramdisk_offset + 2] == b"\x1f\x8b",
            "expected_image_size": expected}


def cpio_entries_from_bytes(ramdisk_data):
    data = gzip.decompress(ramdisk_data)
    entries, offset = [], 0
    while offset + 110 <= len(data) and data[offset:offset + 6] == b"070701":
        fields = [data[offset + 6 + 8 * index: offset + 6 + 8 * (index + 1)] for index in range(13)]
        name_size = int(fields[11], 16)
        file_size = int(fields[6], 16)
        name_start = offset + 110
        name = data[name_start:name_start + name_size - 1].decode(errors="replace")
        entries.append(name)
        offset = (name_start + name_size + 3) & ~3
        offset = (offset + file_size + 3) & ~3
    return entries


def validate_identity_files(identity, product, out_root):
    errors = []
    expected_buildinfo = identity["required_buildinfo"]
    buildinfo_path = product / "obj/PACKAGING/system_build_prop_intermediates/buildinfo.prop"
    buildinfo = {}
    for line in buildinfo_path.read_text().splitlines():
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            buildinfo[key] = value
    for key, value in expected_buildinfo.items():
        if buildinfo.get(key) != value:
            errors.append({"scope": "buildinfo", "key": key, "expected": value,
                           "actual": buildinfo.get(key)})
    number = out_root / "soong/build_number.txt"
    if number.read_text() != expected_buildinfo["ro.build.version.incremental"]:
        errors.append({"scope": "build_number", "expected": expected_buildinfo["ro.build.version.incremental"],
                       "actual": number.read_text()})
    fingerprint_path = product / "build_fingerprint.txt"
    expected_fingerprint = identity["required_final_keys"]["ro.build.fingerprint"] + "\n"
    if fingerprint_path.read_text() != expected_fingerprint:
        errors.append({"scope": "build_fingerprint", "expected": expected_fingerprint,
                       "actual": fingerprint_path.read_text()})
    return {"errors": errors, "buildinfo_members": len(buildinfo)}


def image_ramdisk(path, header):
    with path.open('rb') as image:
        image.seek(header['ramdisk_offset'])
        return image.read(header['ramdisk_size'])


def gate_boot_images(images, expected_fingerprint, forbidden):
    results = {}
    for role in ('boot', 'recovery'):
        path = images[role + '.img']
        header = parse_android_boot(path)
        avb = parse_avb(path)
        descriptor = avb['hash_descriptors']
        if (header['header_version'] != 1 or header['header_size'] != 1648
                or header['page_size'] != 4096 or not header['ramdisk_gzip']
                or header['expected_image_size'] != avb['original_image_size']
                or avb['vbmeta_offset'] != avb['original_image_size']
                or len(descriptor) != 1 or descriptor[0]['partition_name'] != role
                or descriptor[0]['image_size'] != avb['original_image_size']
                or descriptor[0]['hash_algorithm'] != 'sha256'
                or avb['properties'].get(FINGERPRINT_PROPERTY[role]) != expected_fingerprint):
            raise ValueError(f'AVB/v1 gate failed for {role}')
        with path.open('rb') as image:
            boot_header = image.read(1648)
        if b'crux_uboot' in boot_header[64:576] + boot_header[608:1632]:
            raise ValueError(f'{role} carries the retired boot profile')
        encoded = image_ramdisk(path, header)
        entries = set(cpio_entries_from_bytes(encoded))
        required = set(MOUNT_POINTS) if role == 'boot' else {'system/etc/recovery.fstab'}
        if not required <= entries:
            raise ValueError(f'{role} ramdisk is missing: {sorted(required - entries)}')
        if any(Path(name).name in {'adbd_crux', 'fstab.crux_uboot'} for name in entries):
            raise ValueError(f'{role} ramdisk carries the retired boot or ADB profile')
        with gzip.open(io.BytesIO(encoded)) as ramdisk:
            ota_delivery.scan_stream(ramdisk, forbidden, role + ' ramdisk')
        results[role] = {'header': header, 'avb': avb, 'ramdisk_entries': len(entries)}
    dtbo = parse_avb(images['dtbo.img'])
    if dtbo['properties'].get('com.android.build.dtbo.fingerprint') != expected_fingerprint:
        raise ValueError('DTBO AVB fingerprint differs from the OTA build')
    with images['vbmeta.img'].open('rb') as image:
        vbmeta = image.read(124)
    if vbmeta[:4] != b'AVB0' or u32be(vbmeta, 120) != 3:
        raise ValueError('Expected vbmeta with verification and hashtree disabled')
    return results


def verify_block_data(ota, partition, raw, directory):
    """Match the actual written blocks to the property/inventory-checked target image."""
    transfer = ota.read(partition + '.transfer.list').decode().splitlines()
    if len(transfer) < 5 or transfer[0] != '4' or transfer[2:4] != ['0', '0']:
        raise ValueError(f'Unexpected full OTA transfer-list header for {partition}')
    compressed = ota_delivery.extract_member(ota, partition + '.new.dat.br', directory)
    image_size = raw.stat().st_size
    blocks_written = 0
    with raw.open('rb') as image, subprocess.Popen(
            ['brotli', '-d', '-c', str(compressed)], stdout=subprocess.PIPE) as decoder:
        try:
            for command in transfer[4:]:
                op, ranges = command.split()
                count, *endpoints = map(int, ranges.split(','))
                if (op not in {'new', 'zero', 'erase'} or count != len(endpoints) or count % 2
                        or not endpoints or endpoints != sorted(endpoints)):
                    raise ValueError(f'Unexpected full OTA transfer-list command for {partition}')
                for start, end in zip(endpoints[::2], endpoints[1::2]):
                    if not 0 <= start < end <= image_size // 4096:
                        raise ValueError(f'Out-of-range OTA transfer for {partition}')
                    if op == 'erase':
                        continue
                    blocks_written += end - start
                    if op == 'new':
                        image.seek(start * 4096)
                        remaining = (end - start) * 4096
                        while remaining:
                            size = min(remaining, 4 << 20)
                            if decoder.stdout.read(size) != image.read(size):
                                raise ValueError(f'OTA blocks differ from target-files for {partition}')
                            remaining -= size
            if (decoder.stdout.read(1) or decoder.wait()
                    or blocks_written != int(transfer[1])):
                raise ValueError(f'Invalid full OTA block data size for {partition}')
        finally:
            if decoder.poll() is None:
                decoder.kill()
    compressed.unlink()


def verify_build(context, accepted, identity, forbidden=(), *, debugfs='debugfs', simg2img='simg2img'):
    out = Path(context['out_root'])
    build = context['build_number']
    product = out / 'target/product/crux'
    ota_path = product / ota_delivery.ota_name(build)
    target_files = ota_delivery.target_files_path(product, build)
    for path in (ota_path, target_files):
        spec = accepted.get(str(path))
        if not spec or spec['type'] != 'file' or spec['size'] <= 0:
            raise ValueError(f'Missing admitted OTA build input: {path.name}')
        worker.verify_spec(spec)
    identity_files = validate_identity_files(identity, product, out)
    if identity_files['errors']:
        raise ValueError('Frontend identity files differ: ' + json.dumps(identity_files['errors']))
    fingerprint = identity['required_final_keys']['ro.build.fingerprint']
    ota_report = ota_delivery.verify_ota(ota_path, build, fingerprint)
    with tempfile.TemporaryDirectory(prefix='crux-ota-images-') as temporary:
        directory = Path(temporary)
        thumbprint = directory / 'build_thumbprint.txt'
        thumbprint.write_text(identity['frontend_thumbprint'])
        with zipfile.ZipFile(ota_path) as ota, zipfile.ZipFile(target_files) as target:
            for name in ota.namelist():
                if not name.endswith(('.img', '.new.dat.br')):
                    with ota.open(name) as member:
                        ota_delivery.scan_stream(member, forbidden, name)
            boot_images = {}
            for name in ota_delivery.BOOT_MEMBERS:
                path = boot_images[name] = ota_delivery.extract_member(ota, name, directory)
                with path.open('rb') as source, target.open('IMAGES/' + name) as targ:
                    while data := source.read(4 << 20):
                        if data != targ.read(len(data)):
                            raise ValueError(f'{name} differs from target-files')
                    if targ.read(1):
                        raise ValueError(f'{name} differs from target-files')
                    source.seek(0)
                    ota_delivery.scan_stream(source, forbidden, name)
            boot_gate = gate_boot_images(boot_images, fingerprint, forbidden)

            images = {}
            for partition in ota_delivery.BLOCK_PARTITIONS:
                sparse = ota_delivery.extract_member(target, 'IMAGES/' + partition + '.img', directory)
                with sparse.open('rb') as image:
                    needs_conversion = image.read(4) == b'\x3a\xff\x26\xed'
                if needs_conversion:
                    raw = directory / (partition + '.raw.img')
                    subprocess.run([simg2img, str(sparse), str(raw)], check=True)
                    sparse.unlink()
                else:
                    raw = sparse
                images[partition] = raw
                verify_block_data(ota, partition, raw, directory)
                with raw.open('rb') as image:
                    ota_delivery.scan_stream(image, forbidden, partition + ' image')
            props = verify_properties.verify_images(
                identity, product / 'obj/PACKAGING/system_build_prop_intermediates/buildinfo.prop',
                thumbprint, images, debugfs, simg2img)
            if props['status'] != 'success':
                raise ValueError('Image property verification failed: ' + json.dumps(props['errors']))
            if any(entry['key'] in {'ro.vendor.crux.early_adb', 'ro.adb.secure.recovery'}
                   for member in props['property_members'] for entry in member['assignments']):
                raise ValueError('Retired development ADB property in the OTA')
            inventory = image_inventory.check(context['image_inventory'], images, debugfs)
            if any(row['missing'] for row in inventory.values()):
                raise ValueError('Installed files missing from the image: ' + json.dumps(inventory))
    return {'ota': ota_report, 'boot_images': boot_gate, 'properties': props, 'image_inventory': inventory,
            'forbidden_text_checked': len(forbidden)}


def assemble(producers, dependency_root, output, context, identity, source_selection, forbidden):
    directories = [Path(dependency_root) / str(index) for index in range(len(producers))]
    build = context['build_number']
    out = Path(context['out_root'])
    accepted, _ = worker.merge_dependencies(directories, producers, Path(context['source_root']), out)
    gates = verify_build(context, accepted, identity, forbidden)
    name = ota_delivery.ota_name(build)
    path = out / 'target/product/crux' / name
    asset = {'size': path.stat().st_size, 'sha256': worker.digest(path)}
    target = ota_delivery.target_files_path(path.parent, build)
    target_asset = {'size': target.stat().st_size, 'sha256': accepted[str(target)]['sha256']}
    delivery = Path(output) / 'delivery'
    delivery.mkdir(parents=True)
    shutil.copyfile(path, delivery / name)
    checksum = f"{asset['sha256']}  {name}\n"
    (delivery / (name + '.sha256')).write_text(checksum)
    receipt = {'schema_version': 1, 'status': 'success', 'build_number': build,
               'product': 'aosp_crux-userdebug', 'source_selection': source_selection,
               'producers': producers, 'ota': {'name': name, **asset},
               'target_files': {'name': target.name, **target_asset}, 'gates': gates}
    (Path(output) / 'assembly-receipt.json').write_text(json.dumps(receipt, indent=2, sort_keys=True) + '\n')
    return receipt
