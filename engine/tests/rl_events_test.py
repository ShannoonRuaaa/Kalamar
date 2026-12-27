"""Exercise the bundled SDK with a local Unix socket and a synthetic game clock."""
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile

rt = Path(__file__).resolve().parents[1] / "runtime"
sdk = rt / "third_party/rl_achievements"
rc = sdk / "third_party/rcheevos"
cj = sdk / "third_party/cjson"
with tempfile.TemporaryDirectory() as td:
    root = Path(td)
    main = root / "fixture.c"
    main.write_text('''#include "rl_ach_host.h"
int main(void) {
    rl_ach_host_frame(-1);
    rl_ach_host_save_loaded();
    rl_ach_host_casual("cheats");
    rl_ach_host_frame(59999999);
    rl_ach_host_frame(60000000);
    rl_ach_host_frame(60000001);
    return 0;
}
''')
    sources = [main, rt / "rl_ach_host.c", sdk / "src/rl_achievements.c", cj / "cJSON.c",
               *sorted((rc / "src/runtime").glob("*.c")), *sorted((rc / "src/util").glob("*.c"))]
    exe = root / "test"
    subprocess.run(["clang", "-std=gnu11", "-DRC_DISABLE_LUA", "-I", rt, "-I", sdk / "include",
                    "-I", cj, "-I", rc / "include", "-I", rc / "src", *sources, "-lm", "-pthread", "-o", exe], check=True)
    subprocess.run([exe], env=dict(os.environ, RL_SESSION=""), check=True, timeout=5)
    with socket.socket(socket.AF_UNIX) as listener:
        path = str(root / "listener")
        listener.bind(path)
        listener.listen()
        listener.settimeout(5)
        subprocess.run([exe], env=dict(os.environ, RECOMPLAUNCHER="0", RL_SESSION=path), check=True, timeout=5)
        subprocess.run([exe], env=dict(os.environ, RECOMPLAUNCHER="1", RL_SESSION=path), check=True, timeout=5)
        with listener.accept()[0] as conn:
            messages = [json.loads(line) for line in conn.makefile()]
        import select
        assert not select.select([listener], [], [], 0)[0]
    print(messages)
    events = [m for m in messages if m.get("name") == "first_minute"]
    assert len(events) == 1 and events[0]["frame"] == 3
    assert any(m.get("reason") == "cheats" for m in messages)
    assert any("save_loaded" in m.values() for m in messages)
