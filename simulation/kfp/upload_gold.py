import os
import sys

from banking_ml import s3io

bucket = "lakehouse"
s3io.ensure_bucket(bucket)
root = sys.argv[1]
count = 0
total = 0
for table in sorted(os.listdir(root)):
    base = os.path.join(root, table)
    if not os.path.isdir(base):
        continue
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d not in ("_delta_log", "_staged_commits")]
        for fn in sorted(filenames):
            if not fn.endswith(".parquet"):
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, base)
            data = open(full, "rb").read()
            s3io.write_bytes(data, f"gold/{table}/{rel}", bucket)
            count += 1
            total += len(data)
print(f"uploaded {count} objects, {total} bytes to s3://{bucket}/gold")
