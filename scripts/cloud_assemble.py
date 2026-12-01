#!/usr/bin/env python3
"""Admit fresh distributed worker artifacts and assemble an unpublished delivery."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import subprocess
import zipfile

import assemble_dev
import cloud_artifacts
import cloud_schedule
import ota_delivery


BUILD_ID = ota_delivery.BUILD_ID
PRODUCT = ota_delivery.PRODUCT
VARIANT = 'userdebug'
GOALS = ota_delivery.GOALS
STATIC_BUILDINFO = {
    'TARGET_BUILD_TYPE': 'userdebug',
    'TARGET_BUILD_FLAVOR': 'aosp_crux-userdebug',
    'TARGET_DEVICE': 'crux',
    'CUSTOM_DEVICE': 'crux',
    'BUILD_ID': BUILD_ID,
    'PLATFORM_VERSION': '13',
    'BUILD_VERSION_TAGS': 'release-keys',
}

class AssembleError(ValueError):
    pass


def _utc_date(epoch: int) -> str:
    value = datetime.fromtimestamp(epoch, timezone.utc)
    weekdays = ('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun')
    months = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')
    return f'{weekdays[value.weekday()]} {months[value.month - 1]} {value.day:2d} {value:%H:%M:%S} UTC {value.year}'


def _graph_frontend(context: dict) -> tuple[dict, dict]:
    frontend = context.get('frontend')
    if not isinstance(frontend, dict):
        raise AssembleError('Context has no fresh frontend metadata')
    graph = frontend.get('graph_receipt', frontend)
    if not isinstance(graph, dict):
        raise AssembleError('Frontend graph receipt summary is malformed')
    return frontend, graph


def derive_identity(context: dict) -> dict:
    """Build expected properties from admitted graph/capsule metadata, never images."""
    frontend, graph = _graph_frontend(context)
    build_number = context.get('build_number')
    build_datetime = graph.get('build_datetime')
    fingerprint = graph.get('build_fingerprint')
    if (not isinstance(build_number, str) or not build_number.isdecimal()
            or graph.get('status') != 'success' or graph.get('build_number') != build_number
            or type(build_datetime) is not int or build_datetime < 0
            or not isinstance(fingerprint, str)
            or not re.fullmatch(r'Xiaomi/crux/crux:13/' + re.escape(BUILD_ID) + r'/' + re.escape(build_number)
                                + r':userdebug/test-keys', fingerprint)):
        raise AssembleError('Fresh graph identity is incomplete or inconsistent with the build')
    if graph.get('source_root') != context.get('source_root') or graph.get('out_root') != context.get('out_root'):
        raise AssembleError('Fresh graph source/OUT roots differ from the compilation context')
    if graph.get('source_manifest', {}).get('sha256') != context.get('source_manifest_sha256'):
        raise AssembleError('Fresh graph source manifest differs from compilation context')

    build_date_value = frontend.get('build_date')
    if isinstance(build_date_value, str) and build_date_value.strip().isdecimal():
        build_date = int(build_date_value.strip())
    elif type(build_date_value) is int:
        build_date = build_date_value
    else:
        raise AssembleError('Fresh graph build_date scalar must be an admitted epoch')
    buildinfo_env = frontend.get('buildinfo_environment')
    if not isinstance(buildinfo_env, dict):
        raise AssembleError('Context has no admitted buildinfo producer environment')
    for key, expected in STATIC_BUILDINFO.items():
        if buildinfo_env.get(key) != expected:
            raise AssembleError('Buildinfo producer environment differs from admitted product contract: ' + key)
    number_expr = '$(cat OUT/soong/build_number.txt)'
    date_expr = 'date -d @$(cat OUT/build_date.txt)'
    admitted_number_expr = buildinfo_env.get('BUILD_NUMBER')
    if admitted_number_expr == '\\' + number_expr:
        admitted_number_expr = number_expr
    admitted_date_expr = buildinfo_env.get('DATE')
    if admitted_date_expr == 'date -d @\\' + '$(cat OUT/build_date.txt)':
        admitted_date_expr = date_expr
    admitted_description = buildinfo_env.get('PRIVATE_BUILD_DESC')
    escaped_number = '\\' + number_expr
    if isinstance(admitted_description, str) and admitted_description.count(escaped_number) == 1:
        admitted_description = admitted_description.replace(escaped_number, number_expr, 1)
    expected_description_expr = f'aosp_crux-userdebug 13 {BUILD_ID} {number_expr} release-keys'
    if (admitted_number_expr != number_expr or admitted_description != expected_description_expr
            or admitted_date_expr != date_expr):
        raise AssembleError('Buildinfo producer scalar expressions differ from admitted graph')
    literals = {key: buildinfo_env[key] for key in STATIC_BUILDINFO}
    branding = frontend.get('branding_keys')
    expected_branding = {'org.pixelexperience.build_date', 'org.pixelexperience.build_date_utc'}
    if (not isinstance(branding, dict) or set(branding) != expected_branding
            or any(not isinstance(value, str) or not value.strip() for value in branding.values())):
        raise AssembleError('Fresh capsule manifests lack unique PE branding literals')
    branding_epoch = branding.get('org.pixelexperience.build_date_utc', '')
    if not branding_epoch.isdecimal():
        raise AssembleError('Fresh capsule PE branding UTC literal is not an epoch')
    expected_branding_date = datetime.fromtimestamp(int(branding_epoch), timezone.utc).strftime('%Y%m%d-%H%M')
    if branding['org.pixelexperience.build_date'] != expected_branding_date:
        raise AssembleError('Fresh capsule PE branding date does not match its own UTC literal')
    commands = frontend.get('identity_commands')
    if not isinstance(commands, list) or not commands:
        raise AssembleError('Fresh source capsule identity commands are missing')
    command_literals = {key: set() for key in expected_branding}
    for row in commands:
        command = row.get('command', '') if isinstance(row, dict) else ''
        for key, value in re.findall(r'(org\.pixelexperience\.build_date(?:_utc)?)=(\d[\d-]*)', command):
            command_literals.setdefault(key, set()).add(value)
    if any(command_literals.get(key) != {value} for key, value in branding.items()):
        raise AssembleError('PE branding metadata is not uniquely supported by admitted capsule commands')
    thumbprint = frontend.get('build_thumbprint')
    expected_thumbprint = f'13/{BUILD_ID}/{build_number}:userdebug/release-keys\n'
    if not isinstance(thumbprint, str) or thumbprint != expected_thumbprint:
        raise AssembleError('Fresh graph build_thumbprint scalar is missing or malformed')
    absent = frontend.get('absent_partition_namespaces')
    if not isinstance(absent, dict):
        raise AssembleError('Fresh context has no source-derived absent partition policy')
    identity = {
        'schema_version': 1,
        'required_buildinfo': {
            'ro.build.version.incremental': build_number,
            'ro.build.description': expected_description_expr.replace(number_expr, build_number),
            'ro.build.id': literals['BUILD_ID'],
            'ro.build.date.utc': str(build_datetime),
            'ro.build.date': _utc_date(build_date),
            'ro.build.tags': literals['BUILD_VERSION_TAGS'],
            'ro.build.type': literals['TARGET_BUILD_TYPE'],
            'ro.build.flavor': literals['TARGET_BUILD_FLAVOR'],
            'org.pixelexperience.device': literals['CUSTOM_DEVICE'],
        },
        'required_final_keys': {
            'ro.build.version.incremental': build_number,
            'ro.build.fingerprint': fingerprint,
            'ro.system.build.version.incremental': build_number,
            'ro.system.build.fingerprint': fingerprint,
            'ro.system.build.date.utc': str(build_datetime),
            'ro.product.system.name': PRODUCT,
            'ro.adb.secure': '1',
            'persist.sys.usb.config': 'none',
        },
        'branding_keys': dict(branding),
        'frontend_thumbprint': thumbprint,
        'absent_partition_namespaces': absent,
    }
    assemble_dev.verify_properties.validate_expected(identity)
    return identity


def derive_source_selection(context: dict, manifest_path: Path | None = None) -> dict:
    manifest_path = manifest_path or Path(__file__).resolve().parents[1] / 'config/cloud-source-manifest.json'
    manifest_bytes = Path(manifest_path).read_bytes()
    if hashlib.sha256(manifest_bytes).hexdigest() != context.get('source_manifest_sha256'):
        raise AssembleError('Checked-out source manifest differs from the accepted build context')
    manifest = json.loads(manifest_bytes)
    declared = context.get('source_selection')
    if (not isinstance(declared, dict) or declared.get('schema_version') != 1
            or declared.get('build_number') != context.get('build_number')
            or declared.get('source_manifest_sha256') != context.get('source_manifest_sha256')):
        raise AssembleError('Source revision declaration is not pinned to the fresh build')
    expected_projects = [{'path': item['path'], 'revision': item['revision']} for item in manifest['projects']]
    if declared.get('projects') != expected_projects:
        raise AssembleError('Source revision declaration differs from the accepted source manifest')
    frontend, graph = _graph_frontend(context)
    if frontend.get('source_revisions') != expected_projects:
        raise AssembleError('Frontend source revisions differ from the accepted source manifest')
    env = {
        'OUT_DIR': context['out_root'], 'BUILD_NUMBER': context['build_number'],
        'BUILD_FINGERPRINT': graph['build_fingerprint'], 'BUILD_DATETIME': str(graph['build_datetime']),
        'USE_CCACHE': '0', 'CCACHE_DISABLE': '1',
    }
    return {
        'schema_version': 1, 'purpose': 'fresh standard-runner aosp_crux-userdebug build',
        'graph_run': context['graph_run'], 'index_run': context['index_run'],
        'shard_run': context['shard_run'], 'source_run': context['source_run'],
        'build_number': context['build_number'], 'build_datetime': graph['build_datetime'],
        'target_product': PRODUCT, 'target_build_variant': VARIANT, 'goals': list(GOALS),
        'ninja_rom_actions_executed': True, 'source_manifest_sha256': context['source_manifest_sha256'],
        'source_root': context['source_root'], 'env': env,
        'projects': expected_projects,
        'graph_receipt_sha256': graph.get('receipt_sha256'),
        'build_date_epoch': int(frontend['build_date']) if isinstance(frontend['build_date'], str)
                            else frontend['build_date'],
        'kernel_source_alias': context.get('kernel_source_alias'),
    }


def required_exports(context: dict) -> tuple[dict[str, str], set[str]]:
    out = Path(context['out_root'])
    product = out / 'target/product/crux'
    build = context['build_number']
    ota = str(product / ota_delivery.ota_name(build))
    target_files = str(ota_delivery.target_files_path(product, build))
    required = {ota, target_files, str(out / 'soong/build_number.txt'),
                str(product / 'build_fingerprint.txt'),
                str(product / 'obj/PACKAGING/system_build_prop_intermediates/buildinfo.prop')}
    exports = context.get('assembly_exports')
    if not isinstance(exports, dict) or set(exports) != required:
        raise AssembleError('Context does not name exactly the required OTA assembly exports')
    if any(not isinstance(owner, str) or owner not in context['tasks'] for owner in exports.values()):
        raise AssembleError('Assembly output owner is outside the accepted plan')
    if exports[ota] != exports[target_files]:
        raise AssembleError('OTA and extracted target-files must have one packaging task')
    return exports, set(exports.values())


def _fresh_binding(context: dict) -> dict:
    return {key: context[key] for key in ('execution_id', 'pack_run', 'shard_run',
                                          'plan_sha256', 'source_manifest_sha256')}


def _binding(context: dict, task_id: str) -> dict:
    task = context['tasks'][task_id]
    return {'id': task_id, 'run_id': context['execution_id'], 'artifact': 'shard-' + task_id,
            'expected_worker_commit': context['worker_commit'],
            'expected_manifest_sha256': task['manifest_sha256']}


def validate_context(context: dict, manifest_path: Path | None = None) -> tuple[dict, dict, set[str]]:
    if not isinstance(context, dict) or context.get('schema_version') != 1:
        raise AssembleError('Unsupported compile context schema')
    for key in ('execution_id', 'pack_run', 'shard_run', 'graph_run', 'index_run', 'source_run'):
        if not isinstance(context.get(key), str) or not context[key].isdecimal():
            raise AssembleError('Context has invalid run identity: ' + key)
    if (not isinstance(context.get('repository'), str)
            or not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', context['repository'])
            or not isinstance(context.get('worker_commit'), str)
            or not re.fullmatch(r'[a-f0-9]{40}', context['worker_commit'])
            or not isinstance(context.get('plan_sha256'), str)
            or not re.fullmatch(r'[a-f0-9]{64}', context['plan_sha256'])
            or not isinstance(context.get('source_manifest_sha256'), str)
            or not re.fullmatch(r'[a-f0-9]{64}', context['source_manifest_sha256'])):
        raise AssembleError('Context has invalid repository, worker SHA, or manifest/plan pin')
    if any(not isinstance(context.get(key), str) or not Path(context[key]).is_absolute()
           for key in ('source_root', 'out_root')):
        raise AssembleError('Context source/OUT roots must be absolute paths')
    graph_index = context.get('graph_index')
    if (not isinstance(graph_index, dict) or type(graph_index.get('bytes')) is not int
            or graph_index['bytes'] <= 0 or not re.fullmatch(r'[a-f0-9]{64}', graph_index.get('sha256', ''))):
        raise AssembleError('Context has invalid pruned graph identity')
    tasks, waves = context.get('tasks'), context.get('waves')
    try:
        cloud_schedule.validate_context(context)
    except ValueError as error:
        raise AssembleError('Context is not an admitted actual-wave plan: ' + str(error)) from error
    flattened = [task_id for wave in waves for task_id in wave]
    if (len(flattened) != len(tasks) or set(flattened) != set(tasks) or len(set(flattened)) != len(flattened)
            or any(not isinstance(task_id, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', task_id)
                   for task_id in flattened)):
        raise AssembleError('Context waves do not cover each admitted task exactly once')
    completed = set()
    for wave_index, wave in enumerate(waves):
        for task_id in wave:
            task = tasks[task_id]
            if (task.get('id') != task_id or task.get('wave') != wave_index
                    or not isinstance(task.get('manifest_sha256'), str)
                    or not re.fullmatch(r'[a-f0-9]{64}', task['manifest_sha256'])
                    or not isinstance(task.get('depends_on'), list)
                    or not set(task['depends_on']) <= completed):
                raise AssembleError('Invalid task binding or dependency order: ' + str(task_id))
        completed.update(wave)
    frontend, graph = _graph_frontend(context)
    if graph.get('build_number') != context.get('build_number'):
        raise AssembleError('Graph and compile build numbers differ')
    producers, producer_ids = required_exports(context)
    for owner in producer_ids:
        if owner not in tasks:
            raise AssembleError('Assembly output owner is outside the accepted plan: ' + owner)
    derive_identity(context)
    derive_source_selection(context, manifest_path)
    return producers, graph, producer_ids


def _download(run_id: str, repository: str, artifact: str, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=False)
    cloud_artifacts.download_artifacts(run_id, repository, destination, name=artifact)


def _validate_receipt(context: dict, task_id: str, receipt: dict) -> None:
    if receipt.get('diagnostic_only'):
        raise AssembleError('Diagnostic output cannot enter ROM assembly')
    task = context['tasks'][task_id]
    expected = _binding(context, task_id)
    if receipt.get('status') != 'success' or receipt.get('fresh_build') != _fresh_binding(context):
        raise AssembleError('Task is not a successful producer of this compile execution: ' + task_id)
    for key, value in (('id', task_id), ('run_id', context['execution_id']),
                       ('worker_commit', context['worker_commit']), ('manifest_sha256', task['manifest_sha256'])):
        if str(receipt.get(key)) != str(value):
            raise AssembleError('Fresh receipt binding differs for %s:%s' % (key, task_id))
    expected_dependencies = [_binding(context, dependency) for dependency in task['depends_on']]
    if receipt.get('declared_dependencies') != expected_dependencies:
        raise AssembleError('Fresh task imported undeclared producers: ' + task_id)
    if receipt.get('build_environment', {}).get('CCACHE_DISABLE') != '1':
        raise AssembleError('Fresh task did not disable ccache: ' + task_id)
    if receipt.get('archive_sha256') is None or receipt.get('status') != 'success':
        raise AssembleError('Fresh task has no successful output archive: ' + task_id)
    if not isinstance(receipt.get('outputs'), list):
        raise AssembleError('Fresh task has no output inventory: ' + task_id)
    if context.get('reuse_policy') is not None:
        input_identity = task.get('input_identity')
        descriptor = task.get('reuse_descriptor')
        if (not isinstance(input_identity, str) or not re.fullmatch(r'[a-f0-9]{64}', input_identity)
                or not isinstance(descriptor, dict) or descriptor.get('input_identity') != input_identity
                or descriptor.get('execution_digest') != context['reuse_policy'].get('execution_digest')):
            raise AssembleError('Task lacks the admitted reuse input identity: ' + task_id)
        import cloud_reuse
        try:
            cloud_reuse.validate_receipt(context, receipt, task_id)
        except ValueError as error:
            raise AssembleError('Reuse provenance validation failed for %s: %s' % (task_id, error)) from error


def admit_producers(context: dict, staging: Path, downloader=_download,
                    manifest_path: Path | None = None) -> tuple[list[dict], Path]:
    exports, _, producer_ids = validate_context(context, manifest_path)
    staging = Path(staging)
    receipts_root = staging / 'fresh-receipts'
    receipts_root.mkdir(parents=True, exist_ok=False)
    receipts = {}
    # All tasks are required, not just output owners: assembly is admitted only
    # after the complete dependency-ordered build succeeded from the cold plan.
    for task_id in sorted(context['tasks']):
        directory = receipts_root / task_id
        downloader(context['execution_id'], context['repository'], 'fresh-receipt-' + task_id, directory)
        receipt_path = directory / 'receipt.json'
        if not receipt_path.is_file() or receipt_path.is_symlink():
            raise AssembleError('Missing fresh task receipt: ' + task_id)
        receipt = json.loads(receipt_path.read_text())
        _validate_receipt(context, task_id, receipt)
        receipts[task_id] = receipt

    if context.get('reuse_policy') is not None:
        import cloud_reuse
        try:
            cloud_reuse.validate_summary(context, {
                'reuse': {task_id: receipt['reuse'] for task_id, receipt in receipts.items()},
                'output_identity': {task_id: receipt['outputs'] for task_id, receipt in receipts.items()},
            })
        except ValueError as error:
            raise AssembleError('Reuse dependency provenance validation failed: ' + str(error)) from error

    output_root = staging / 'producers'
    output_root.mkdir()
    bindings = []
    specs_by_owner = {}
    for index, task_id in enumerate(sorted(producer_ids)):
        directory = output_root / str(index)
        downloader(context['execution_id'], context['repository'], 'shard-' + task_id, directory)
        output_receipt_path = directory / 'receipt.json'
        if not output_receipt_path.is_file() or output_receipt_path.is_symlink():
            raise AssembleError('Missing output artifact receipt: ' + task_id)
        receipt = json.loads(output_receipt_path.read_text())
        if receipt != receipts[task_id]:
            raise AssembleError('Output artifact receipt differs from its fresh lineage receipt: ' + task_id)
        specs = {item['path']: item for item in receipt['outputs'] if isinstance(item, dict) and isinstance(item.get('path'), str)}
        if len(specs) != len(receipt['outputs']):
            raise AssembleError('Output receipt has invalid or duplicate output specs: ' + task_id)
        specs_by_owner[task_id] = specs
        bindings.append(_binding(context, task_id))

    for path, owner in exports.items():
        spec = specs_by_owner.get(owner, {}).get(path)
        if spec is None:
            raise AssembleError('Declared output owner receipt does not own path: ' + path)
        if spec.get('type') != 'file' or type(spec.get('size')) is not int or spec['size'] <= 0:
            raise AssembleError('Assembly output has unexpected type/size: ' + path)
    return bindings, output_root


def assemble(context_path: Path, output: Path, staging: Path, downloader=_download,
             assembler=assemble_dev.assemble, manifest_path: Path | None = None, forbidden=()) -> dict:
    context = json.loads(Path(context_path).read_text())
    staging, output = Path(staging), Path(output)
    if staging.exists() and any(staging.iterdir()):
        raise AssembleError('Assembly staging directory must be empty')
    staging.mkdir(parents=True, exist_ok=True)
    identity = derive_identity(context)
    source_selection = derive_source_selection(context, manifest_path)
    bindings, dependency_root = admit_producers(context, staging, downloader, manifest_path)
    try:
        receipt = assembler(bindings, dependency_root, output, context, identity, source_selection, forbidden)
        if receipt.get('status') != 'success':
            raise AssembleError('Fresh assembly gates failed: ' + str(receipt.get('error', 'unknown error')))
    except (ValueError, KeyError, zipfile.BadZipFile, subprocess.CalledProcessError) as error:
        reused_tasks = []
        if context.get('reuse_policy') is not None:
            for task_id in sorted(context['tasks']):
                receipt_path = staging / 'fresh-receipts' / task_id / 'receipt.json'
                task_receipt = json.loads(receipt_path.read_text())
                if task_receipt.get('reuse', {}).get('mode') == 'reused':
                    reused_tasks.append(task_id)
        output.mkdir(parents=True, exist_ok=True)
        evidence = {'schema_version': 1, 'status': 'failed', 'failure_class': 'content-validation',
                    'stage': 'assemble', 'execution_id': context['execution_id'],
                    'worker_commit': context['worker_commit'], 'build_number': context['build_number'],
                    'reused_tasks': reused_tasks, 'error': str(error)}
        (output / 'validation-failure.json').write_text(json.dumps(evidence, indent=2, sort_keys=True) + '\n')
        raise
    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--context', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--staging', required=True)
    args = parser.parse_args(argv)
    try:
        forbidden = tuple(line for line in os.environ.get('CRUX_FORBID_TEXT', '').splitlines() if line)
        if not forbidden:
            raise AssembleError('CRUX_FORBID_TEXT is missing or empty')
        receipt = assemble(Path(args.context), Path(args.output), Path(args.staging), forbidden=forbidden)
    except (OSError, KeyError, TypeError, ValueError, zipfile.BadZipFile, subprocess.CalledProcessError) as error:
        print('cloud_assemble: ' + str(error), file=sys.stderr)
        return 1
    print(json.dumps({'status': receipt['status'], 'ota': receipt['ota']}, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
