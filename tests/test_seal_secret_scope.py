import base64
import json
import pathlib
import shutil
import subprocess
import tempfile
import unittest


@unittest.skipUnless(all(shutil.which(x) for x in ("kubeseal", "openssl", "bash")),
                     "kubeseal, openssl and bash are required")
class SealScopeTest(unittest.TestCase):
    def test_merge_preserves_scope_and_existing_keys(self):
        script = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "seal-secret.sh"
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            key, cert = root / "key.pem", root / "cert.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048",
                            "-keyout", str(key), "-out", str(cert), "-days", "1",
                            "-nodes", "-subj", "/CN=local-test"], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            secret = json.dumps({"apiVersion": "v1", "kind": "Secret",
                                 "metadata": {"name": "sample", "namespace": "test"},
                                 "data": {"first": "b25l"}})
            for scope in ("strict", "namespace-wide", "cluster-wide"):
                with self.subTest(scope=scope):
                    sealed = subprocess.run(
                        ["kubeseal", "--scope", scope, "--cert", str(cert), "--format", "json"],
                        input=secret, text=True, capture_output=True, check=True).stdout
                    out = root / (scope + ".yaml")
                    out.write_text(sealed)
                    subprocess.run(["bash", str(script), "test/sample", "--cert", str(cert),
                                    "--out", str(out), "second=two"],
                                   capture_output=True, check=True)
                    unsealed = subprocess.run(
                        ["kubeseal", "--recovery-unseal", "--recovery-private-key", str(key),
                         "--format", "json"], input=out.read_text(), text=True,
                        capture_output=True, check=True).stdout
                    data = json.loads(unsealed)["data"]
                    self.assertEqual({k: base64.b64decode(v) for k, v in data.items()},
                                     {"first": b"one", "second": b"two"})


if __name__ == "__main__":
    unittest.main()
