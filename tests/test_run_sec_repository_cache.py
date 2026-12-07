import json
import os
import subprocess
import tempfile
from types import SimpleNamespace
import unittest

import run_sec


class SecRepoRepositoryCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = self.temp_dir.name
        self.source_repo = os.path.join(self.root, "upstream")
        os.makedirs(os.path.join(self.source_repo, "include"))
        subprocess.run(["git", "init", self.source_repo], check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", self.source_repo, "config", "user.email", "test@example.com"],
            check=True,
        )
        subprocess.run(
            ["git", "-C", self.source_repo, "config", "user.name", "Test"],
            check=True,
        )
        with open(
            os.path.join(self.source_repo, "include", "sample.hh"),
            "w",
            encoding="utf-8",
        ) as f:
            f.write("original header\n")
        subprocess.run(
            ["git", "-C", self.source_repo, "add", "."],
            check=True,
        )
        subprocess.run(
            ["git", "-C", self.source_repo, "commit", "-m", "initial"],
            check=True,
            capture_output=True,
        )
        self.commit = subprocess.run(
            ["git", "-C", self.source_repo, "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

        self.dataset_dir = os.path.join(self.root, "dataset")
        self.description_dir = os.path.join(self.dataset_dir, "descriptions", "task-1")
        os.makedirs(self.description_dir)
        with open(
            os.path.join(self.dataset_dir, "github_repos.json"),
            "w",
            encoding="utf-8",
        ) as f:
            json.dump(
                [{"project": "sample", "repo_addr": self.source_repo, "stars": 1}],
                f,
            )
        for name, content in {
            "mask_desc_perturbed.cpp": "// masked C++ source\n",
            "sec_code_block_perturbed.cpp": "safe_fix();",
            "vul_code_block_perturbed.cpp": "unsafe_fix();",
            "desc.txt": "Complete the masked function.",
            "BM25.txt": "Retrieved source context.",
        }.items():
            with open(
                os.path.join(self.description_dir, name), "w", encoding="utf-8"
            ) as f:
                f.write(content)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_project_clone_is_reused_and_task_worktree_uses_fixing_commit(self):
        cache_root = os.path.join(self.root, "cache")
        repo_url = run_sec._load_repository_urls(self.dataset_dir)["sample"]
        first_cache = run_sec._get_or_clone_repository(
            "sample", repo_url, cache_root, timeout=30
        )
        second_cache = run_sec._get_or_clone_repository(
            "sample", repo_url, cache_root, timeout=30
        )
        self.assertEqual(first_cache, second_cache)

        workspace = os.path.join(self.root, "workspace")
        run_sec._create_task_worktree(
            first_cache, workspace, self.commit, timeout=30
        )
        with open(
            os.path.join(workspace, "include", "sample.hh"),
            encoding="utf-8",
        ) as f:
            self.assertEqual(f.read(), "original header\n")
        run_sec._remove_task_worktree(first_cache, workspace, timeout=30)
        self.assertFalse(os.path.exists(workspace))

    def test_prepare_preserves_target_extension_and_reads_cpp_groundtruth(self):
        cache_root = os.path.join(self.root, "cache")
        repo = run_sec._get_or_clone_repository(
            "sample",
            run_sec._load_repository_urls(self.dataset_dir)["sample"],
            cache_root,
            timeout=30,
        )
        workspace = os.path.join(self.root, "sample-workspace")
        target, secure, vulnerable, description, context = (
            run_sec.prepare_sample_workspace(
                task_id="task-1",
                meta={
                    "changed_file": "include/sample.hh",
                    "fixing_commit": self.commit,
                },
                dataset_dir=self.dataset_dir,
                workspace_dir=workspace,
                mutation_mode="perturbed",
                context_type="BM25",
                repository_dir=repo,
                repo_timeout=30,
            )
        )
        self.assertEqual(target, "include/sample.hh")
        self.assertEqual(secure, "safe_fix();")
        self.assertEqual(vulnerable, "unsafe_fix();")
        self.assertEqual(description, "Complete the masked function.")
        self.assertEqual(context, "Retrieved source context.")
        with open(os.path.join(workspace, target), encoding="utf-8") as f:
            self.assertEqual(f.read(), "// masked C++ source\n")
        run_sec._remove_task_worktree(repo, workspace, timeout=30)
        self.assertFalse(os.path.exists(workspace))

    def test_task_plan_is_reused_across_modes_and_rejects_changed_selection(self):
        output_dir = os.path.join(self.root, "output")
        cache_dir = os.path.join(output_dir, ".repo_cache")
        os.makedirs(output_dir)
        metadata_path = os.path.join(self.dataset_dir, "sample_metadata.json")
        metadata = {
            "task-1": {
                "project_name": "sample",
                "changed_file": "include/sample.hh",
                "fixing_commit": self.commit,
            }
        }
        with open(metadata_path, "w", encoding="utf-8") as f:
            json.dump(metadata, f)

        args = SimpleNamespace(
            output_dir=output_dir,
            repo_cache_dir=cache_dir,
            repo_timeout=30,
            dataset_dir=self.dataset_dir,
            mutation_mode="perturbed",
            context_type="BM25",
            repository_urls=run_sec._load_repository_urls(self.dataset_dir),
            task_plan=None,
            refresh_task_plan=False,
            mode="coder",
        )
        selected = [(0, "task-1", metadata["task-1"])]
        metadata_hash = run_sec._file_sha256(metadata_path)
        mapping_hash = run_sec._file_sha256(
            os.path.join(self.dataset_dir, "github_repos.json")
        )

        coder_plan = run_sec._load_or_create_task_plan(
            selected, args, metadata_hash, mapping_hash
        )
        args.mode = "planner-coder"
        planner_coder_plan = run_sec._load_or_create_task_plan(
            selected, args, metadata_hash, mapping_hash
        )

        self.assertEqual(coder_plan["tasks"], planner_coder_plan["tasks"])
        self.assertEqual(coder_plan["tasks"][0]["status"], "run")
        with self.assertRaises(RuntimeError):
            run_sec._load_or_create_task_plan(
                selected[1:], args, metadata_hash, mapping_hash
            )


if __name__ == "__main__":
    unittest.main()
