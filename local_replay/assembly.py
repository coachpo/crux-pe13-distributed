#!/usr/bin/env python3
"""Local-only adapter for the standard OTA assembly gates."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import replay
import container
import assemble_dev
import cloud_assemble
import cloud_reuse
import worker


def source_selection(context, manifest_path):
    if worker.digest(manifest_path) != context['source_manifest_sha256']:
        raise ValueError('Source manifest differs from the selected source pins')
    if not replay.local_preparation(context):
        result = cloud_assemble.derive_source_selection(context, manifest_path)
    else:
        manifest = replay.read(manifest_path)
        expected = [{'path': item['path'], 'revision': item['revision']} for item in manifest['projects']]
        frontend, graph = cloud_assemble._graph_frontend(context)
        if (manifest['source_root'] != context['source_root']
                or expected != context['source_selection']['projects']
                or frontend.get('source_revisions') != expected):
            raise ValueError('Local frontend/source selection differs from the locked manifest')
        result = {'schema_version': 1, 'build_number': context['build_number'],
                  'build_datetime': graph['build_datetime'], 'source_root': context['source_root'],
                  'source_manifest_sha256': context['source_manifest_sha256'], 'projects': expected,
                  'target_product': 'aosp_crux', 'target_build_variant': 'userdebug',
                  'kernel_source_alias': context.get('kernel_source_alias')}
    result.update(diagnostic_only=True, purpose='Local cold OTA diagnostic; no publication')
    return result


def execute():
    record = replay.read('/inputs/input.json')
    if (record.get('schema') != replay.SCHEMA or record.get('diagnostic_only') is not True
            or record.get('operation') != 'assembly'):
        raise ValueError('Expected a local-only assembly input record')
    replay.check_file(record['context'], '/inputs/context.json')
    replay.check_file(record['source_manifest'], '/inputs/source-manifest.json')
    context = replay.read('/inputs/context.json')
    replay.validate_reference(context, next(iter(context['tasks'])))
    if cloud_reuse.execution_digest(replay.ROOT) != record['execution_digest']:
        raise ValueError('Assembly implementation differs from the input record')
    source, out = Path(context['source_root']), Path(context['out_root'])
    if os.path.lexists(source) or os.path.lexists(out):
        raise ValueError('Local assembly requires a fresh SOURCE/OUT namespace')
    container.reject_actions_environment(os.environ)
    environment = cloud_reuse.native_environment()
    environment['PATH'] += ':/usr/sbin:/sbin'
    os.environ.clear(); os.environ.update(environment)
    actions_context = None
    if record.get('actions_context'):
        replay.check_file(record['actions_context'], '/inputs/actions-context.json')
        actions_context = replay.read('/inputs/actions-context.json')
    _, producers = cloud_assemble.required_exports(context)
    if (len(record['dependencies']) != len(producers)
            or {item['id'] for item in record['dependencies']} != producers):
        raise ValueError('Assembly inputs must cover exactly the required producer set')
    directories = []
    for item in record['dependencies']:
        directory = Path('/inputs/dependencies') / item['id']
        replay.check_file(item['receipt'], directory / 'receipt.json')
        replay.check_file(item['archive'], directory / 'outputs.tar.zst')
        receipt = replay.admit_dependency(context, item['id'], directory, item['kind'],
                                           record['context']['sha256'], actions_context)
        if any(not Path(spec['path']).is_relative_to(out) for spec in receipt['outputs']):
            raise ValueError('Assembly producer exports outside the reviewed OUT namespace')
        directories.append(directory)
    accepted, _ = worker.merge_dependencies(directories)
    identity = cloud_assemble.derive_identity(context)
    selection = source_selection(context, Path('/inputs/source-manifest.json'))
    output = Path('/diagnostic-output')
    gates = assemble_dev.verify_build(context, accepted, identity)
    result = {'schema': replay.SCHEMA, 'diagnostic_only': True, 'status': 'success',
              'publication_admission': False,
              'context_sha256': record['context']['sha256'], 'execution_digest': record['execution_digest'],
              'source_selection': selection, 'producer_inputs': record['dependencies'],
              'identity': identity, 'gates': gates}
    (output / 'local-assembly.json').write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps({'schema': replay.SCHEMA, 'diagnostic_only': True, 'status': 'success'}), flush=True)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(execute())
    except Exception as error:
        Path('/diagnostic-output/local-assembly.json').write_text(json.dumps({
            'schema': replay.SCHEMA, 'diagnostic_only': True, 'status': 'failed',
            'publication_admission': False,
            'error_type': type(error).__name__, 'error': str(error)}, indent=2) + '\n')
        raise
