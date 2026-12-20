"""Train a synthetic binary risk classifier on CUDA without accessing customer data."""

import json
import math
import socket


def main() -> int:
    result = {"host": socket.gethostname()}
    try:
        import torch
    except ModuleNotFoundError as exc:
        print(json.dumps({**result, "error": str(exc)}))
        return 1
    if not torch.cuda.is_available():
        print(json.dumps({**result, "error": "CUDA unavailable"}))
        return 1

    torch.manual_seed(42)
    x = torch.randn(512, 8, device="cuda")
    y = (x[:, :1] + x[:, 1:2] > 1).float()
    model = torch.nn.Linear(8, 1, device="cuda")
    optimizer = torch.optim.SGD(model.parameters(), lr=0.2)
    criterion = torch.nn.BCEWithLogitsLoss()
    with torch.no_grad():
        initial = criterion(model(x), y).item()
    for _ in range(50):
        optimizer.zero_grad(set_to_none=True)
        criterion(model(x), y).backward()
        optimizer.step()
    with torch.no_grad():
        final = criterion(model(x), y).item()
    ok = math.isfinite(initial) and math.isfinite(final) and final < initial
    print(json.dumps({**result, "gpu": torch.cuda.get_device_name(),
                      "initial": initial, "final": final, "ok": ok}))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
