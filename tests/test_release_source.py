import hashlib
from io import BytesIO
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import cloud_assemble
import cloud_reuse
import release_source as source
import ota_delivery

# These scripts take the repository they serve from the Actions runtime; a fork's name
# proves nothing here is tied to the maintained repository.
FORK = "owner/fork"
_environment = mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": FORK})


def setUpModule():
    _environment.start()


def tearDownModule():
    _environment.stop()


BUILD = "2026110303"
COMPILE_RUN = "42018017251"
ASSEMBLY_RUN = "42059779500"
TAG = "crux-pe13-2026110303-v1"
WORKER = "b" * 40
OTA = ota_delivery.ota_name(BUILD)
OTA_BYTES = b"fixture ota"
TARGET = f"aosp_crux-target_files-{BUILD}.zip"
TARGET_SHA = "1" * 64
GATE = {"post_build": ota_delivery.fingerprint(BUILD)}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def valid_summary():
    producers = []
    policy = source.cloud_schedule.load_policy()
    for wave in range(policy['wave_capacity']):
        for shard in range(5):
            ident = f"w{wave:03}-s{shard:03}"
            producers.append({"id": ident, "run_id": COMPILE_RUN,
                              "artifact": "shard-" + ident,
                              "expected_worker_commit": WORKER,
                              "expected_manifest_sha256": "c" * 64})
    return {"schema_version": 1, "status": "success", "task_count": len(producers), "execution_id": COMPILE_RUN,
            "worker_commit": WORKER,
            "fresh_build": {"execution_id": COMPILE_RUN, "pack_run": "1", "shard_run": "2",
                            "plan_sha256": "d" * 64, "source_manifest_sha256": "e" * 64},
            "producers": producers,
            "waves": [[p['id'] for p in producers if int(p['id'][1:4]) == wave]
                      for wave in range(policy['wave_capacity'])],
            "schedule_policy": policy}


def make_artifact(producers, missing=None, bad_sum=False, bad_source=False, altered_asset=False,
                  foreign_ota=False):
    data = b"wrong OTA for this build" if foreign_ota else OTA_BYTES
    record = {"schema_version": 1, "status": "success", "build_number": BUILD, "product": source.PRODUCT,
              "ota": {"name": OTA, "size": len(data), "sha256": sha(data)}, "producers": producers,
              "target_files": {"name": TARGET, "size": 20, "sha256": TARGET_SHA},
              "source_selection": {"shard_run": "wrong" if bad_source else "2",
                                   "source_manifest_sha256": "0" * 64 if bad_source else "e" * 64,
                                   "build_number": BUILD, "target_product": "aosp_crux",
                                   "target_build_variant": "userdebug", "goals": ["otapackage"],
                                   "env": {"USE_CCACHE": "0", "CCACHE_DISABLE": "1",
                                           "BUILD_FINGERPRINT": ota_delivery.fingerprint(BUILD)}},
              "gates": {"ota": GATE, "properties": {"status": "success"}, "forbidden_text_checked": 2,
                        "image_inventory": {"system": {"missing": []}, "vendor": {"missing": []}}}}
    result = BytesIO()
    with zipfile.ZipFile(result, "w", zipfile.ZIP_STORED) as archive:
        contents = {f"delivery/{OTA}": b"altered" if altered_asset else data,
                    f"delivery/{OTA}.sha256": f"{'0' * 64 if bad_sum else sha(data)}  {OTA}\n",
                    "assembly-receipt.json": json.dumps(record)}
        for name, value in contents.items():
            if name != missing:
                archive.writestr(name, value)
    return result.getvalue()


def valid_context(summary, owner_count=4):
    """Build a compact compile context whose output-owner set is configurable."""
    producers = summary["producers"]
    task_ids = [producer["id"] for producer in producers]
    task_by_id = {producer["id"]: {
        "id": producer["id"], "wave": int(producer["id"][1:4]), "category": "other", "depends_on": [],
        "manifest_sha256": producer["expected_manifest_sha256"],
    } for producer in producers}
    waves = [list(wave) for wave in summary['waves']]
    out_root = "/tmp/accepted-out"
    product = out_root + "/target/product/crux"
    required_paths = [
        product + "/" + OTA,
        str(ota_delivery.target_files_path(Path(product), BUILD)),
        out_root + "/soong/build_number.txt",
        product + "/build_fingerprint.txt",
        product + "/obj/PACKAGING/system_build_prop_intermediates/buildinfo.prop",
    ]
    owners = [producer["id"] for producer in producers[:owner_count]]
    owner_index = (0, 0, 1, 2, 3)
    return {
        "schema_version": 1,
        "execution_id": COMPILE_RUN,
        "worker_commit": WORKER,
        "repository": FORK,
        "build_number": BUILD,
        "pack_run": summary["fresh_build"]["pack_run"],
        "shard_run": summary["fresh_build"]["shard_run"],
        "graph_run": "3",
        "index_run": "4",
        "source_run": "5",
        "source_manifest_sha256": summary["fresh_build"]["source_manifest_sha256"],
        "plan_sha256": summary["fresh_build"]["plan_sha256"],
        "source_root": "/tmp/accepted-source",
        "out_root": out_root,
        "waves": waves,
        "schedule_policy": summary['schedule_policy'],
        "tasks": task_by_id,
        "assembly_exports": {path: owners[owner_index[index] % len(owners)] for index, path in enumerate(required_paths)},
    }


def add_reuse_provenance(summary, context, with_reuse):
    context['reuse_policy'] = {'schema_version': 1, 'version': 1, 'force_cold': False,
                               'execution_digest': 'f' * 64}
    reuse, output_identity = {}, {}
    for task_id, task in context['tasks'].items():
        task['input_identity'] = 'b' * 64
        task['reuse_descriptor'] = {'input_identity': 'b' * 64, 'execution_digest': 'f' * 64}
        outputs = [
            {"path": path, "type": "file", "mode": 0o644,
             "size": len(OTA_BYTES) if path.endswith(OTA) else 20,
             "sha256": sha(OTA_BYTES) if path.endswith(OTA) else TARGET_SHA}
            for path, owner in context["assembly_exports"].items() if owner == task_id
        ]
        native = {'schema_version': 1, 'id': task_id, 'run_id': '41999999999' if with_reuse else COMPILE_RUN,
                  'worker_commit': 'c' * 40 if with_reuse else WORKER, 'manifest_sha256': task['manifest_sha256'],
                  'status': 'success', 'outputs': outputs,
                  'build_environment': {'CCACHE_DISABLE': '1'}}
        basis = cloud_reuse.content_basis(context, task_id, {'CCACHE_DISABLE': '1'}, {})
        origin = {'repository': context['repository'], 'run_id': native['run_id'],
                  'worker_commit': native['worker_commit'], 'task_id': task_id,
                  'receipt_sha256': cloud_reuse.digest(native), 'artifact_id': 123,
                  'artifact_digest': 'sha256:' + 'd' * 64}
        reuse[task_id] = cloud_reuse.envelope(context, task_id, basis, native, origin if with_reuse else None)
        output_identity[task_id] = outputs
    summary['reuse'] = reuse
    summary['output_identity'] = output_identity


class ReleaseSourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def invoke(self, *, mutate_summary=None, mutate_context=None, mutate_record_producers=None,
               mutate_assembly=None, bad_zip_digest=False, tag=TAG,
               owner_count=4, with_reuse=False, cold_retry_of=None, **kwargs):
        summary = valid_summary()
        if mutate_summary:
            mutate_summary(summary)
        context = valid_context(summary, owner_count)
        add_reuse_provenance(summary, context, with_reuse)
        if cold_retry_of is not None:
            context.setdefault('reuse_policy', {})['cold_retry_of'] = str(cold_retry_of)
        _, expected_owners = cloud_assemble.required_exports(context)
        producers_by_id = {producer["id"]: producer for producer in summary["producers"]}
        record_producers = [producers_by_id[ident] for ident in sorted(expected_owners)]
        if mutate_record_producers:
            mutate_record_producers(record_producers, summary)
        if mutate_context:
            mutate_context(context)
        summary_zip = BytesIO()
        with zipfile.ZipFile(summary_zip, "w") as archive:
            archive.writestr("build-summary.json", json.dumps(summary))
        context_zip = BytesIO()
        with zipfile.ZipFile(context_zip, "w") as archive:
            archive.writestr("context.json", json.dumps(context))
        assembly_zip = make_artifact(record_producers, **kwargs)
        runs = {
            ASSEMBLY_RUN: {"id": int(ASSEMBLY_RUN), "conclusion": "success", "status": "completed",
                           "event": "workflow_dispatch", "head_branch": "main", "path": source.ASSEMBLY_WORKFLOW,
                           "display_title": "Verify fresh PE13 compilation " + COMPILE_RUN, "head_sha": WORKER},
            COMPILE_RUN: {"id": int(COMPILE_RUN), "conclusion": "success", "status": "completed",
                          "event": "workflow_dispatch", "head_branch": "main", "path": source.COMPILE_WORKFLOW,
                          "display_title": ("Fresh PE13 compile " + BUILD +
                              (" cold retry of " + str(cold_retry_of) if cold_retry_of is not None else "")),
                          "head_sha": WORKER},
        }
        if mutate_assembly:
            mutate_assembly(runs[ASSEMBLY_RUN])

        def info(ident, name, data, wrong=False):
            return {name: {"id": ident, "name": name, "digest": "sha256:" + ("f" * 64 if wrong else sha(data)),
                           "size_in_bytes": len(data), "expired": False}}

        inventory = {ASSEMBLY_RUN: info(77, f"cloud-fresh-rom-{COMPILE_RUN}", assembly_zip, wrong=bad_zip_digest),
                     COMPILE_RUN: {**info(66, "cloud-fresh-build-summary", summary_zip.getvalue()),
                                   **info(67, "cloud-build-context", context_zip.getvalue())}}
        data_by_id = {"77": assembly_zip, "66": summary_zip.getvalue(),
                      "67": context_zip.getvalue()}
        with mock.patch.dict("os.environ", {"GH_TOKEN": "test-token"}), \
                mock.patch.object(source, "_json_api", side_effect=lambda path, _: runs[path.rsplit("/", 1)[1]]), \
                mock.patch.object(source.cloud_layers, "artifact_inventory", side_effect=lambda run, *_: inventory[run]), \
                mock.patch.object(source.cloud_layers, "_open_retry",
                                  side_effect=lambda request: BytesIO(data_by_id[request.full_url.split("/")[-2]])), \
                mock.patch.object(ota_delivery, "verify_ota", return_value=GATE):
            work = Path(tempfile.mkdtemp(dir=self.root))
            return source.verify_source(ASSEMBLY_RUN, tag, work)

    def test_verifies_lineage_and_ota(self):
        result = self.invoke()
        self.assertEqual((result.compile_run, result.assembly_commit, result.build), (COMPILE_RUN, WORKER, BUILD))
        self.assertEqual(result.ota.name, OTA)
        self.assertEqual(result.ota_sha256, sha(result.ota.read_bytes()))
        self.assertEqual(result.reuse_provenance["w000-s000"]["mode"], "built")

    def test_verified_build_exposes_compact_reuse_origin_map(self):
        result = self.invoke(with_reuse=True)
        self.assertEqual(set(result.reuse_provenance), {item['id'] for item in valid_summary()['producers']})
        reused = result.reuse_provenance['w000-s000']
        self.assertEqual(reused['mode'], 'reused')
        self.assertEqual(reused['origin'], {'run_id': '41999999999', 'worker_commit': 'c' * 40,
                                            'artifact_id': 123, 'artifact_digest': 'sha256:' + 'd' * 64})
        self.assertNotIn('outputs', reused)
        self.assertNotIn('native_receipt', reused)

    def test_reused_content_failure_is_typed_only_after_provenance_validation(self):
        with self.assertRaises(source.ReuseContentError) as caught:
            self.invoke(with_reuse=True, altered_asset=True)
        error = caught.exception
        self.assertEqual(error.execution_id, COMPILE_RUN)
        self.assertEqual(error.worker_commit, WORKER)
        self.assertEqual(error.build_number, BUILD)
        self.assertTrue(error.reused_tasks)

    def test_cold_retry_title_must_match_context_policy(self):
        self.assertEqual(self.invoke(with_reuse=True, cold_retry_of='41999999999').compile_run, COMPILE_RUN)
        with self.assertRaisesRegex(source.SourceError, 'cold-retry title differs'):
            self.invoke(with_reuse=True, cold_retry_of='41999999999',
                        mutate_context=lambda context: context['reuse_policy'].__setitem__(
                            'cold_retry_of', '41999999998'))

    def test_github_request_errors_are_transport_not_content_failures(self):
        with mock.patch.object(source.cloud_layers, '_request', side_effect=OSError('offline')):
            with self.assertRaises(source.SourceTransportError):
                source._json_api('actions/runs/1', 'token')
        with mock.patch.object(source.cloud_layers, '_open_retry', side_effect=OSError('offline')):
            with self.assertRaises(source.SourceTransportError):
                source._download_zip({'id': 7, 'digest': 'sha256:' + 'a' * 64},
                                     self.root, 'token')

    def test_assembly_producer_set_is_derived_from_output_owners_not_a_fixed_count(self):
        for owner_count in (1, 2, 4):
            with self.subTest(owner_count=owner_count):
                self.assertEqual(self.invoke(owner_count=owner_count).compile_run, COMPILE_RUN)

    def test_rejects_missing_extra_duplicate_and_foreign_assembly_producers(self):
        mutations = {
            "missing": lambda producers, summary: producers.pop(),
            "extra": lambda producers, summary: producers.append(summary["producers"][-1]),
            "duplicate": lambda producers, summary: producers.__setitem__(-1, dict(producers[0])),
            "foreign": lambda producers, summary: producers.__setitem__(-1, {
                **summary["producers"][-1], "id": "w999-s000", "artifact": "shard-w999-s000"}),
        }
        for label, mutate in mutations.items():
            with self.subTest(label=label), self.assertRaisesRegex(source.SourceError, "producer bindings differ"):
                self.invoke(mutate_record_producers=mutate)

    def test_rejects_an_assembly_producer_with_foreign_compile_binding(self):
        def mutate(producers, summary):
            producers[0] = {**producers[0], "run_id": "999"}
        with self.assertRaisesRegex(source.SourceError, "bindings differ"):
            self.invoke(mutate_record_producers=mutate)

    def test_rejects_context_from_another_compile_execution_or_plan(self):
        for field, value in (("execution_id", "999"), ("worker_commit", "f" * 40),
                             ("repository", "other/repository"), ("build_number", "2026110399"),
                             ("plan_sha256", "f" * 64), ("source_manifest_sha256", "f" * 64)):
            with self.subTest(field=field), self.assertRaisesRegex(source.SourceError, "context identity|fresh binding"):
                self.invoke(mutate_context=lambda context, field=field, value=value:
                            context.__setitem__(field, value))

    def test_rejects_context_tasks_that_differ_from_summary_bindings(self):
        def missing_task(context):
            context["tasks"].pop("w000-s000")

        with self.assertRaisesRegex(source.SourceError, "tasks differ"):
            self.invoke(mutate_context=missing_task)

        def altered_task_manifest(context):
            context["tasks"]["w000-s000"]["manifest_sha256"] = "f" * 64

        with self.assertRaisesRegex(source.SourceError, "producer binding differs"):
            self.invoke(mutate_context=altered_task_manifest)

    def test_release_summary_revalidates_reuse_and_dependency_output_bindings(self):
        summary = valid_summary()
        context = valid_context(summary)
        context['reuse_policy'] = {'schema_version': 1, 'version': 1, 'force_cold': False,
                                   'execution_digest': 'f' * 64}
        context['tasks']['w001-s000']['depends_on'] = ['w000-s000']
        outputs = {task_id: [] for task_id in context['tasks']}
        outputs['w000-s000'] = [{'path': '/tmp/accepted-out/generated', 'type': 'file',
                                 'mode': 0o644, 'size': 2, 'sha256': 'a' * 64}]
        reuse, output_identity = {}, {}
        for task_id, task in context['tasks'].items():
            task['input_identity'] = 'b' * 64
            task['reuse_descriptor'] = {'input_identity': 'b' * 64, 'execution_digest': 'f' * 64}
            dependencies = {dep: {'outputs': outputs[dep]} for dep in task['depends_on']}
            runtime = {'CCACHE_DISABLE': '1'}
            basis = cloud_reuse.content_basis(context, task_id, runtime, dependencies)
            native = {'schema_version': 1, 'id': task_id, 'run_id': COMPILE_RUN,
                      'worker_commit': WORKER, 'manifest_sha256': task['manifest_sha256'],
                      'status': 'success', 'outputs': outputs[task_id],
                      'build_environment': {'CCACHE_DISABLE': '1'}}
            reuse[task_id] = cloud_reuse.envelope(context, task_id, basis, native)
            output_identity[task_id] = outputs[task_id]
        summary['reuse'] = reuse
        summary['output_identity'] = output_identity

        source._assembly_producer_bindings(context, summary, COMPILE_RUN,
                                           {'head_sha': WORKER}, BUILD)
        tampered = json.loads(json.dumps(summary))
        tampered['output_identity']['w000-s000'][0]['sha256'] = 'c' * 64
        with self.assertRaisesRegex(source.SourceError, 'reuse provenance'):
            source._assembly_producer_bindings(context, tampered, COMPILE_RUN,
                                               {'head_sha': WORKER}, BUILD)

        partial = json.loads(json.dumps(summary))
        partial['reuse'].pop(summary['waves'][-1][0])
        with self.assertRaisesRegex(source.SourceError, 'does not cover every'):
            source._assembly_producer_bindings(context, partial, COMPILE_RUN,
                                               {'head_sha': WORKER}, BUILD)

    def test_rejects_missing_assembly_role_and_owner_outside_compile_context(self):
        def missing_ota(context):
            context["assembly_exports"].pop("/tmp/accepted-out/target/product/crux/" + OTA)

        with self.assertRaisesRegex(source.SourceError, "invalid assembly output owners"):
            self.invoke(mutate_context=missing_ota)

        def foreign_owner(context):
            context["assembly_exports"]["/tmp/accepted-out/target/product/crux/" + OTA] = "w999-s000"

        with self.assertRaisesRegex(source.SourceError, "outside the accepted plan"):
            self.invoke(mutate_context=foreign_owner)

        def split_packaging(context):
            artifact = "/tmp/accepted-out/target/product/crux/" + OTA
            context["assembly_exports"][artifact] = next(
                ident for ident in context["tasks"] if ident != context["assembly_exports"][artifact])

        with self.assertRaisesRegex(source.SourceError, "one packaging task"):
            self.invoke(mutate_context=split_packaging)

    def test_rejects_wrong_tag_workflow_or_failed_assembly(self):
        with self.assertRaisesRegex(source.SourceError, "invalid release tag"):
            self.invoke(tag="dev-pe13-2026110303-v1")
        with self.assertRaisesRegex(source.SourceError, "wrong workflow"):
            self.invoke(mutate_assembly=lambda run: run.update(path="wrong.yml"))
        with self.assertRaisesRegex(source.SourceError, "did not complete successfully"):
            self.invoke(mutate_assembly=lambda run: run.update(conclusion="failure"))

    def test_rejects_untrusted_zip_bytes(self):
        with self.assertRaisesRegex(source.SourceError, "ZIP digest differs"):
            self.invoke(bad_zip_digest=True)

    def test_rejects_wrong_producer_lineage(self):
        with self.assertRaises(source.SourceError):
            self.invoke(mutate_summary=lambda summary: summary["producers"][0].update(run_id="3"))

    def test_rejects_incomplete_artifacts(self):
        for missing in (f"delivery/{OTA}.sha256", f"delivery/{OTA}"):
            with self.subTest(missing=missing), self.assertRaisesRegex(source.SourceError, "missing required files"):
                self.invoke(missing=missing)

    def test_rejects_bad_or_altered_delivery_bytes(self):
        for kwargs in ({"bad_sum": True}, {"altered_asset": True}):
            with self.subTest(**kwargs), self.assertRaisesRegex(source.SourceError, "checksum asset|OTA bytes differ"):
                self.invoke(**kwargs)

    def test_rejects_source_selection_not_bound_to_fresh_compile(self):
        with self.assertRaises(source.SourceError):
            self.invoke(bad_source=True)

    def test_rejects_an_ota_with_consistent_assembly_receipt_but_wrong_compile_bytes(self):
        with self.assertRaisesRegex(source.SourceError, "differs from its admitted compile export"):
            self.invoke(foreign_ota=True)

    def test_summary_requires_every_task_and_every_declared_actual_wave(self):
        def grow(summary):
            summary["producers"].append(dict(summary["producers"][-1], id="w005-s005", artifact="shard-w005-s005"))
            summary["task_count"] = len(summary["producers"])
            summary['waves'][5].append('w005-s005')
        self.assertEqual(self.invoke(mutate_summary=grow).compile_run, COMPILE_RUN)
        with self.assertRaisesRegex(source.SourceError, "bind every compiled task"):
            self.invoke(mutate_summary=lambda summary: summary["producers"].pop())

        def drop_last_wave(summary):
            last = set(summary['waves'][-1])
            summary["producers"] = [p for p in summary["producers"] if p["id"] not in last]
            summary["task_count"] = len(summary["producers"])
        with self.assertRaisesRegex(source.SourceError, "every declared actual-wave task"):
            self.invoke(mutate_summary=drop_last_wave)

    def test_summary_requires_an_explicit_wave_inventory_and_policy(self):
        for key in ('waves', 'schedule_policy'):
            summary = valid_summary()
            summary.pop(key)
            with self.subTest(key=key), self.assertRaises(source.SourceError):
                source._validate_summary(summary, COMPILE_RUN, WORKER)

    def test_summary_accepts_a_shorter_complete_plan_but_not_a_future_wave_binding(self):
        summary = valid_summary()
        summary['waves'] = summary['waves'][:2]
        summary['producers'] = [p for p in summary['producers'] if int(p['id'][1:4]) < 2]
        summary['task_count'] = len(summary['producers'])
        source._validate_summary(summary, COMPILE_RUN, WORKER)
        summary['waves'][0], summary['waves'][1] = summary['waves'][1], summary['waves'][0]
        with self.assertRaisesRegex(source.SourceError, 'declared actual wave'):
            source._validate_summary(summary, COMPILE_RUN, WORKER)


if __name__ == "__main__":
    unittest.main()
