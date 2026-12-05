"""Renewal guards use synthetic identities and never contact an iPhone or Apple."""
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
import plistlib
import shutil
import subprocess
from types import SimpleNamespace
from pathlib import Path
import tempfile
import tarfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("renew", Path(__file__).parents[1] / "ios/renew_signing.py")
renew = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(renew)


class RenewalTests(unittest.TestCase):
    def setUp(self):
        self.config = dict(teamID="TESTTEAM", bundleID="test.wheel", deviceUDID="PHONE-UDID",
                           branch="test", repository="https://github.com/test/wheel")
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.profile = {"TeamIdentifier": ["TESTTEAM"], "ProvisionedDevices": ["PHONE-UDID"],
                        "Entitlements": {"application-identifier": "TESTTEAM.test.wheel"},
                        "ExpirationDate": self.now + timedelta(days=7), "CreationDate": self.now}

    def test_renewed_profile_matches_identity_and_extends_expiry(self):
        self.assertEqual(renew.validate_profile(self.profile, self.config, self.now + timedelta(days=1), self.now),
                         self.now + timedelta(days=7))

    def test_wrong_team_bundle_or_device_stops_renewal(self):
        for key, value in (("teamID", "OTHER"), ("bundleID", "test.other"), ("deviceUDID", "OTHER")):
            with self.subTest(key=key), self.assertRaises(renew.RenewalError):
                renew.validate_profile(self.profile, dict(self.config, **{key: value}), now=self.now)

    def test_old_short_lived_or_expired_profile_is_not_renewal(self):
        with self.assertRaisesRegex(renew.RenewalError, "did not extend"):
            renew.validate_profile(self.profile, self.config, self.profile["ExpirationDate"], self.now)
        for hours in (-1, 24, 143):
            with self.subTest(hours=hours), self.assertRaisesRegex(renew.RenewalError, "six days"):
                renew.validate_profile(dict(self.profile, ExpirationDate=self.now + timedelta(hours=hours)),
                                       self.config, now=self.now)

    def test_mac_preflight_does_not_query_a_connected_phone(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "ios").mkdir()
            (root / "ios/Signing.local.xcconfig").write_text("// local test signing")
            original_stat = Path.stat
            def host_stat(path, *args, **kwargs):
                return SimpleNamespace(st_uid=501) if path == Path("/dev/console") else original_stat(path, *args, **kwargs)
            with patch.object(Path, "stat", host_stat), patch.object(renew, "ROOT", root), patch.object(renew.os, "getuid", return_value=501), patch.object(renew, "command") as command:
                renew.Renewal(self.config, root).preflight()
                command.assert_not_called()
                with self.assertRaisesRegex(renew.RenewalError, "incomplete"):
                    renew.Renewal(dict(self.config, deviceUDID=""), root).preflight()
            with patch.object(Path, "stat", host_stat), patch.object(renew.os, "getuid", return_value=-1):
                with self.assertRaisesRegex(renew.RenewalError, "Mac desktop"):
                    renew.Renewal(self.config, root).preflight()

    @unittest.skipUnless(Path("/bin/zsh").is_file(), "The SSH entry requires macOS zsh")
    def test_ssh_entry_allows_only_check_and_renew(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            entry = root / "renew_signing_ssh.sh"
            shutil.copyfile(Path(__file__).parents[1] / "ios/renew_signing_ssh.sh", entry)
            (root / "renew_signing.py").write_text("import sys; print(sys.argv[1:])")
            for original, mode in (("check", "--check"), ("renew", "--shortcut")):
                result = subprocess.run(["/bin/zsh", str(entry)], capture_output=True, text=True,
                                        env=dict(os.environ, SSH_ORIGINAL_COMMAND=original))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), repr([mode]))
            marker = root / "injected"
            for original in ("", " check", "renew now", "check\nrenew", f"check; touch {marker}", f"$(touch {marker})"):
                with self.subTest(original=original):
                    result = subprocess.run(["/bin/zsh", str(entry)], capture_output=True, text=True,
                                            env=dict(os.environ, SSH_ORIGINAL_COMMAND=original))
                    self.assertEqual(result.returncode, 64)
            self.assertFalse(marker.exists())

    def test_cached_profile_must_have_been_issued_during_this_run(self):
        with self.assertRaisesRegex(renew.RenewalError, "fresh"):
            renew.validate_profile(dict(self.profile, CreationDate=self.now - timedelta(hours=1)),
                                   self.config, now=self.now, started=self.now)

    def test_profile_refresh_is_scoped_and_failure_restores_original(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cache, run = root / "cache", root / "run"
            cache.mkdir(); run.mkdir()
            original, other = cache / "wheel.mobileprovision", cache / "other.mobileprovision"
            original.write_bytes(b"original"); other.write_bytes(b"other")
            def profile(path):
                return self.profile if path == original else dict(self.profile, TeamIdentifier=["OTHER"])
            with patch.object(renew, "read_profile", side_effect=profile):
                with self.assertRaisesRegex(renew.RenewalError, "build failed"):
                    with renew.ProfileRefresh(self.config, run, directories=[cache]) as refresh:
                        self.assertEqual(refresh.previous, self.profile["ExpirationDate"])
                        self.assertFalse(original.exists())
                        self.assertEqual(other.read_bytes(), b"other")
                        raise renew.RenewalError("build failed")
            self.assertEqual(original.read_bytes(), b"original")
            self.assertEqual(json.loads((run / "profile-refresh.json").read_text())["status"], "restored")

    def test_success_keeps_new_profile_and_does_not_restore_old_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cache, run = root / "cache", root / "run"
            cache.mkdir(); run.mkdir()
            original = cache / "wheel.mobileprovision"
            original.write_bytes(b"original")
            with patch.object(renew, "read_profile", return_value=self.profile):
                with renew.ProfileRefresh(self.config, run, directories=[cache]):
                    (cache / "new.mobileprovision").write_bytes(b"new")
            self.assertFalse(original.exists())
            self.assertEqual((cache / "new.mobileprovision").read_bytes(), b"new")
            self.assertEqual(json.loads((run / "profile-refresh.json").read_text())["status"], "completed")

    def test_interrupted_run_restores_profile_and_stops_before_another_build(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cache, run = root / "cache", root / "run"
            cache.mkdir(); run.mkdir()
            original = cache / "wheel.mobileprovision"
            original.write_bytes(b"original")
            with patch.object(renew, "read_profile", return_value=self.profile):
                renew.ProfileRefresh(self.config, run, directories=[cache]).__enter__()
            with self.assertRaisesRegex(renew.RenewalError, "interrupted"):
                renew.recover_interrupted(root)
            self.assertEqual(original.read_bytes(), b"original")

    def test_build_waits_for_a_genuinely_new_cached_profile(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "profile.mobileprovision").write_bytes(b"profile")
            refresh = renew.ProfileRefresh(self.config, root, self.now, directories=[root])
            old = dict(self.profile, ExpirationDate=self.now)
            with patch.object(renew, "read_profile", side_effect=[old, self.profile]) as read, patch.object(renew.time, "sleep"), patch.object(renew, "datetime") as clock:
                clock.now.return_value = self.now
                renew.wait_for_fresh_profile(refresh, self.now)
                self.assertEqual(read.call_count, 2)
            with self.assertRaisesRegex(renew.RenewalError, "no build was started"):
                renew.wait_for_fresh_profile(refresh, self.now, timeout=0)

    def test_wrong_remote_is_rejected_before_signing(self):
        with patch.object(renew, "command", return_value="https://github.com/other/wheel"), patch.object(renew, "github_branch_head") as lookup:
            with self.assertRaisesRegex(renew.RenewalError, "repository does not match"):
                renew.github_revision(self.config)
            lookup.assert_not_called()

    def test_archive_uses_pinned_remote_tip_and_preserves_dirty_checkout(self):
        with tempfile.TemporaryDirectory() as folder:
            remote, work = Path(folder) / "remote", Path(folder) / "work"
            def git(root, *args):
                return subprocess.check_output(["/usr/bin/git", "-C", str(root), *args], text=True).strip()
            remote.mkdir()
            git(remote, "init", "-b", "official")
            git(remote, "config", "user.name", "Fixture")
            git(remote, "config", "user.email", "fixture@example.invalid")
            source = remote / "source.txt"
            source.write_text("previous")
            git(remote, "add", "source.txt")
            git(remote, "commit", "-qm", "previous")
            git(remote, "clone", "-q", str(remote), str(work))
            git(work, "switch", "-c", "development")
            (work / "source.txt").write_text("staged")
            git(work, "add", "source.txt")
            (work / "source.txt").write_text("unfinished")
            (work / "untracked.txt").write_text("private")
            def local_state():
                return (git(work, "show-ref"), git(work, "branch", "--show-current"),
                        git(work, "write-tree"), git(work, "status", "--porcelain"),
                        (work / "source.txt").read_bytes(), (work / "untracked.txt").read_bytes())
            before = local_state()
            fetch_head = work / ".git/FETCH_HEAD"
            fetch_head.write_text("previous fetch")
            config = dict(self.config, branch="official", repository=str(remote))
            with patch.object(renew, "ROOT", work):
                source.write_text("official build")
                git(remote, "commit", "-qam", "release")
                sha = renew.github_revision(config)
                self.assertEqual(sha, git(remote, "rev-parse", "HEAD"))
                self.assertNotEqual(subprocess.run(["git","-C",str(work),"cat-file","-e",sha],
                                                   stderr=subprocess.DEVNULL).returncode, 0)
                source.write_text("next version")
                git(remote, "commit", "-qam", "next")
                archive = Path(folder) / "source.tar"
                renew.archive_revision(sha, archive)
                with tarfile.open(archive) as contents:
                    self.assertEqual(contents.getnames(), ["source.txt"])
                    self.assertEqual(contents.extractfile("source.txt").read(), b"official build")
                self.assertEqual(renew.github_revision(config), git(remote, "rev-parse", "HEAD"))
                self.assertEqual(before, local_state())
                self.assertEqual(fetch_head.read_text(), "previous fetch")

    def test_github_read_uses_existing_proxy_without_changing_host_environment(self):
        for explicit in ({}, {"HTTPS_PROXY": "http://explicit.invalid:8080"}):
            with self.subTest(explicit=explicit), patch.dict(renew.os.environ, explicit, clear=True), patch.object(renew.urllib.request, "getproxies", return_value={"https": "http://127.0.0.1:12345"}), patch.object(renew.subprocess, "Popen") as popen:
                process = popen.return_value.__enter__.return_value
                process.communicate.return_value = ("a"*40 + " refs/heads/test", "")
                process.returncode = 0
                self.assertEqual(renew.github_branch_head("test"), "a"*40)
                env = popen.call_args.kwargs["env"]
                self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")
                if explicit:
                    self.assertNotIn("https_proxy", env)
                    self.assertEqual(env["HTTPS_PROXY"], explicit["HTTPS_PROXY"])
                else:
                    self.assertEqual(env["https_proxy"], "http://127.0.0.1:12345")
                self.assertNotIn("https_proxy", renew.os.environ)

    def test_github_timeout_stops_its_own_process_group_before_signing(self):
        with patch.object(renew.subprocess, "Popen") as popen, patch.object(renew.os, "killpg") as kill:
            process = popen.return_value.__enter__.return_value
            process.pid = 12345
            process.communicate.side_effect = [subprocess.TimeoutExpired("git", 20), ("", "")]
            with self.assertRaisesRegex(renew.RenewalError, "No signing or build was started"):
                renew.github_branch_head("test")
            self.assertTrue(popen.call_args.kwargs["start_new_session"])
            kill.assert_called_once_with(12345, renew.signal.SIGKILL)
            self.assertEqual(process.communicate.call_args_list[0].kwargs["timeout"], 20)

    def test_all_modes_produce_only_a_local_build_receipt(self):
        for mode in ("--check", "--build-only", "--renew"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                (root / "ios").mkdir()
                (root / "ios/Renew.local.json").write_text(json.dumps(self.config))
                with patch.object(renew, "ROOT", root), patch.object(renew, "github_revision", return_value="sha"), patch.object(renew.Renewal, "preflight"), patch.object(renew.Renewal, "build", return_value=(Path("Wheel.app"), self.profile["ExpirationDate"], {})) as build:
                    self.assertEqual(renew.main([mode]), 0)
                    self.assertEqual(build.call_count, 0 if mode == "--check" else 1)
                self.assertFalse((root / "ios/.renewal/last-install.json").exists())

    def test_dual_renewal_rolls_back_both_profiles_when_embedded_watch_is_stale(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cache = root / "cache"
            cache.mkdir()
            run = root / "run"
            run.mkdir()
            config = dict(self.config, watchDeviceUDID="WATCH")
            renewal = renew.Renewal(config, run)
            watch_id = renewal.watch["bundleID"]
            watch_profile = dict(self.profile, ProvisionedDevices=["WATCH"],
                                 Entitlements={"application-identifier": "TESTTEAM." + watch_id})
            for name in ("phone", "watch"):
                (cache / (name + ".mobileprovision")).write_bytes(name.encode())
            watch_dir = run / "watch"
            watch_dir.mkdir()
            embedded = root / "WheelWatch.app"
            embedded.mkdir()
            (embedded / "Info.plist").write_bytes(plistlib.dumps({
                "CFBundleIdentifier": watch_id, "WKCompanionAppBundleIdentifier": self.config["bundleID"]}))
            def read(path):
                return self.profile if path.stem == "phone" else watch_profile
            with patch.object(renew, "read_profile", side_effect=read):
                with self.assertRaisesRegex(renew.RenewalError, "six days|extend"):
                    with renew.ProfileRefresh(config, run, directories=[cache]), \
                         renew.ProfileRefresh(renewal.watch, watch_dir, directories=[cache]) as watch:
                        self.assertFalse(any(cache.iterdir()))
                        renew.verify_signed_package(embedded, watch, self.now, companion=self.config["bundleID"])
                self.assertEqual({p.stem for p in cache.iterdir()}, {"phone", "watch"})
                with self.assertRaisesRegex(renew.RenewalError, "different iPhone"):
                    renew.verify_signed_package(embedded, watch, self.now, companion="other.app")

    def test_interrupted_dual_refresh_recovers_watch_and_legacy_phone_manifest(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            run = root / "run"
            (run / "watch").mkdir(parents=True)
            for path in (run, run / "watch"):
                cache = path / "cache"
                cache.mkdir()
                original = cache / "profile.mobileprovision"
                original.write_bytes(b"old")
                with patch.object(renew, "read_profile", return_value=self.profile):
                    renew.ProfileRefresh(self.config, path, directories=[cache]).__enter__()
            with self.assertRaisesRegex(renew.RenewalError, "interrupted"):
                renew.recover_interrupted(root)
            for path in (run, run / "watch"):
                self.assertEqual((path / "cache/profile.mobileprovision").read_bytes(), b"old")

    def test_pair_installs_only_with_both_ready_and_resumes_after_partial_transfer(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            phone = root / "Products/Debug-iphoneos/Wheel.app"
            watch = phone / "Watch/WheelWatch.app"
            watch.mkdir(parents=True)
            expiry = datetime.now(timezone.utc) + timedelta(days=7)
            targets = [("PHONE-UDID", "test.wheel", phone), ("WATCH", "test.wheel.watchkitapp", watch)]
            details = {u: dict(bundleID=b, deviceUDID=u, builtApp=str(a), profileExpires=expiry.isoformat())
                       for u, b, a in targets}
            receipt = dict(details["PHONE-UDID"], teamID="TESTTEAM", commit="abc", watch=details["WATCH"])
            profiles = {a: dict(self.profile, UUID=u, ExpirationDate=expiry, ProvisionedDevices=[u],
                                Entitlements={"application-identifier": "TESTTEAM." + b}) for u, b, a in targets}
            locations = {u: "old" for u, _, _ in targets}
            transfers = []
            phone_ready = False
            fail_phone = True
            def device(run, label, udid, action, *args):
                if action == ["info", "lockState"]:
                    return dict(passcodeRequired=udid == "PHONE-UDID" and not phone_ready, unlockedSinceBoot=True)
                if action == ["info", "apps"]:
                    return {"apps": [dict(bundleIdentifier=details[udid]["bundleID"], url=locations[udid])]}
                if action == ["profile", "list"]:
                    return {"provisioningProfiles": [dict(uuid=udid)]}
                self.assertEqual(action, ["install", "app"])
                transfers.append(udid)
                if udid == "PHONE-UDID" and fail_phone:
                    raise renew.RenewalError("Connection interrupted")
                locations[udid] = "new"
                return {"installedApplications": [dict(bundleID=details[udid]["bundleID"], installationURL="new")]}
            with patch.object(renew, "command"), patch.object(renew, "device_result", side_effect=device), \
                 patch.object(renew, "read_profile", side_effect=lambda p: profiles[p.parent]):
                with self.assertRaisesRegex(renew.RenewalError, "Unlock"):
                    renew.install_pair(receipt, root)
                self.assertEqual(transfers, [])
                phone_ready = True
                with self.assertRaisesRegex(renew.RenewalError, "interrupted"):
                    renew.install_pair(receipt, root)
                self.assertFalse((root / "last-install.json").exists())
                fail_phone = False
                renew.install_pair(receipt, root)
                self.assertEqual(transfers, ["WATCH", "PHONE-UDID", "PHONE-UDID"])
                self.assertEqual(json.loads((root / "last-install.json").read_text())["commit"], "abc")


    def test_three_app_partial_failure_names_target_and_continues(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            run = state / 'run'
            run.mkdir()
            expiry = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
            phone = dict(builtApp=str(run/'Products/Debug-iphoneos/Wheel.app'), profileExpires=expiry,
                         commit='abc', watch=dict(profileExpires=expiry))
            pointer = dict(installState=str(run), profileExpires=expiry)
            for failure in ('Watch', 'iPhone', 'WatchPointer', None):
                with self.subTest(failure=failure):
                    def install(name, *_):
                        if name == failure:
                            raise renew.RenewalError('Device connection — Unlock the device.')
                    with patch.object(renew.Renewal, 'preflight'), patch.object(renew, 'wheel_packages', return_value=phone), \
                         patch.object(renew, 'pointer_package', return_value=pointer), patch.object(renew, 'install_checked', side_effect=install) as send:
                        self.assertEqual(renew.renew_three(self.config, state, run), int(bool(failure)))
                    self.assertEqual([c.args[0] for c in send.call_args_list], ['Watch', 'iPhone', 'WatchPointer'])
                    result = json.loads((run/'result.json').read_text())
                    self.assertEqual(len(result['verifiedExpirations']), 2 if failure else 3)
                    if failure:
                        self.assertEqual(sum('Unlock' in item for item in result['apps'].values()), 1)

    def test_remote_failure_keeps_mouse_independent(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            pointer = dict(installState=tmp, profileExpires=(self.now + timedelta(days=7)).isoformat())
            with patch.object(renew.Renewal, 'preflight'), patch.object(renew, 'github_revision', side_effect=renew.RenewalError('offline')), \
                 patch.object(renew, 'pointer_package', return_value=pointer), patch.object(renew, 'install_checked') as install:
                self.assertEqual(renew.renew_three(dict(self.config, watchDeviceUDID='WATCH'), state, state), 1)
                self.assertEqual([c.args[0] for c in install.call_args_list], ['WatchPointer'])
            result = json.loads((state/'result.json').read_text())
            self.assertIn('GitHub source', result['apps']['iPhone Wheel'])
            self.assertEqual(list(result['verifiedExpirations']), ['Apple Watch WatchPointer'])

    def test_physical_build_uses_registered_watch_and_surfaces_xcode_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            def fail(args, **kw):
                self.assertIn('platform=watchOS,id=WATCH', args)
                self.assertNotIn('generic/platform=watchOS', args)
                self.assertNotIn('install', args)
                kw['log'].write_text('Xcode: error: Unable to communicate with Apple.')
                raise renew.RenewalError('build failed')
            with patch.object(renew, 'command', side_effect=fail):
                with self.assertRaisesRegex(renew.RenewalError, 'communicate with Apple'):
                    renew.physical_watch_build(run/'project', 'WheelWatch', {'deviceUDID':'WATCH'}, run)

    def test_pointer_cache_requires_same_source_team_and_device(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root/'Watch/WatchPointer.xcodeproj'
            project.mkdir(parents=True)
            (project/'project.pbxproj').write_text('project')
            source = project.parent/'Mouse.swift'
            source.write_text('first')
            package = root/'WatchPointer.app'
            package.mkdir()
            c = dict(self.config, watchDeviceUDID='WATCH', watchPointer=dict(project=str(project), bundleID='mouse.app'))
            receipt = dict(teamID=c['teamID'], deviceUDID='WATCH', bundleID='mouse.app', builtApp=str(package),
                           profileExpires=(datetime.now(timezone.utc) + timedelta(days=7)).isoformat(),
                           source=renew.pointer_source(project))
            path = root/'last-pointer-build.json'
            path.write_text(json.dumps(receipt))
            self.assertEqual(renew.pointer_package(c, root, root), receipt)
            path.write_text(json.dumps(dict(receipt, deviceUDID='ANOTHER')))
            with self.assertRaisesRegex(renew.RenewalError, 'another app or device'):
                renew.pointer_package(c, root, root)
            path.write_text(json.dumps(receipt))
            source.write_text('second')
            with patch.object(renew, 'ProfileRefresh', side_effect=renew.RenewalError('new build')):
                with self.assertRaisesRegex(renew.RenewalError, 'new build'):
                    renew.pointer_package(c, root, root)

    def test_pointer_failure_cannot_turn_verified_wheel_pair_into_three_successes(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            expiry = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
            wheel = dict(builtApp=str(state/'Products/Debug-iphoneos/Wheel.app'), profileExpires=expiry,
                         commit='abc', watch=dict(profileExpires=expiry))
            with patch.object(renew.Renewal, 'preflight'), patch.object(renew, 'wheel_packages', return_value=wheel), \
                 patch.object(renew, 'pointer_package', side_effect=renew.RenewalError('Missing project')), patch.object(renew, 'install_checked'):
                self.assertEqual(renew.renew_three(self.config, state, state), 1)
            result = json.loads((state/'result.json').read_text())
            self.assertEqual(len(result['verifiedExpirations']), 2)
            self.assertIn('Missing project', result['apps']['Apple Watch WatchPointer'])


    def test_recent_matching_profile_survives_source_rebuild_but_wrong_watch_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = root/'cache'
            cache.mkdir()
            old = cache/'recent.mobileprovision'
            old.write_bytes(b'original')
            expiry = datetime.now(timezone.utc) + timedelta(days=6, hours=22)
            profile = dict(self.profile, UUID='recent', ExpirationDate=expiry,
                           CreationDate=expiry - timedelta(days=7))
            app = root/'Test.app'
            app.mkdir()
            (app/'Info.plist').write_bytes(plistlib.dumps(dict(CFBundleIdentifier=self.config['bundleID'])))
            with patch.object(renew, 'read_profile', return_value=profile):
                with renew.ProfileRefresh(self.config, root, expiry, [cache], reuse_recent=True) as ref:
                    self.assertEqual(old.read_bytes(), b'original')
                    self.assertEqual(renew.verify_signed_package(app, ref, datetime.now(timezone.utc)), expiry)
                    with patch.object(renew, 'read_profile', return_value=dict(profile, ProvisionedDevices=['OTHER'])):
                        with self.assertRaisesRegex(renew.RenewalError, 'device'):
                            renew.verify_signed_package(app, ref, datetime.now(timezone.utc))

    def test_non_cached_pointer_build_uses_its_own_project_and_verifies_signed_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root/'Watch/WatchPointer.xcodeproj'
            project.mkdir(parents=True)
            (project/'project.pbxproj').write_text('project')
            c = dict(self.config, watchDeviceUDID='WATCH', watchPointer=dict(project=str(project), bundleID='mouse.app'))
            expiry = datetime.now(timezone.utc) + timedelta(days=7)
            with patch.object(renew, 'ProfileRefresh') as refresh, patch.object(renew, 'physical_watch_build') as build, \
                 patch.object(renew, 'command') as verify_code, patch.object(renew, 'verify_signed_package', return_value=expiry) as verify_app:
                receipt = renew.pointer_package(c, root, root)
            self.assertEqual(build.call_args.args[:2], (project.resolve(), 'WatchPointer'))
            self.assertEqual(build.call_args.args[2]['deviceUDID'], 'WATCH')
            self.assertEqual(build.call_args.args[2]['bundleID'], 'mouse.app')
            self.assertIn('--strict', verify_code.call_args.args[0])
            self.assertEqual(str(verify_app.call_args.args[0]), receipt['builtApp'])
            self.assertTrue(refresh.call_args.kwargs['reuse_recent'])
            self.assertEqual(receipt, json.loads((root/'last-pointer-build.json').read_text()))


if __name__ == "__main__":
    unittest.main()
