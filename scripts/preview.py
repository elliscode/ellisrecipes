"""Builds the website from s3/ with the real generator and serves it, without touching AWS.

    uv run --no-project --python 3.14 --with boto3 python scripts/preview.py

Then open http://localhost:8000. Run it again after changing a recipe or a blog post.
"""

import argparse
import functools
import hashlib
import http.server
import importlib.util
import io
import os
import pathlib
import tempfile

from botocore.exceptions import ClientError

REPO = pathlib.Path(__file__).resolve().parent.parent


class LocalS3:
    """Reads from s3/, but writes to a separate folder, so that generated files don't end up in the repo."""

    def __init__(self, source, output):
        self.source = source
        self.output = output

    def path(self, key):
        written = self.output / key
        return written if written.exists() else self.source / key

    def get_object(self, Bucket, Key):
        if not self.path(Key).is_file():
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": Key}}, "GetObject")
        return {"Body": io.BytesIO(self.path(Key).read_bytes())}

    def put_object(self, Bucket, Key, Body, ContentType=None):
        path = self.output / Key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(Body)

    def delete_object(self, Bucket, Key):
        (self.output / Key).unlink(missing_ok=True)

    def list_objects_v2(self, Bucket, Prefix):
        found = []
        for root in (self.source, self.output):
            for path in root.rglob("*"):
                key = path.relative_to(root).as_posix()
                if path.is_file() and key.startswith(Prefix):
                    found.append({"Key": key, "ETag": f'"{hashlib.md5(path.read_bytes()).hexdigest()}"'})
        return {"Contents": sorted(found, key=lambda item: item["Key"])} if found else {}


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, s3, **kwargs):
        self.s3 = s3
        super().__init__(*args, **kwargs)

    def translate_path(self, path):
        relative = os.path.relpath(super().translate_path(path), self.directory)
        return str(self.s3.path(relative)) + ("/" if path.split("?")[0].endswith("/") else "")

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


def build(output):
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
    spec = importlib.util.spec_from_file_location("generator", REPO / "lambda" / "lambda_function.py")
    generator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(generator)
    generator.s3 = LocalS3(REPO / "s3", pathlib.Path(output))
    generator.temp_path = os.path.join(output, "index.tmp")
    generator.generate_index()
    return generator.s3


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    port = parser.parse_args().port
    with tempfile.TemporaryDirectory() as output:
        handler = functools.partial(Handler, s3=build(output), directory=output)
        with http.server.ThreadingHTTPServer(("127.0.0.1", port), handler) as server:
            print(f"Serving http://localhost:{port} (Ctrl+C to stop)")
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
