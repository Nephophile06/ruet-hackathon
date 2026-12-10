"""Replay Night_Watch_Night_0.json against a local app or a live URL."""
import asyncio
import json
import sys

import httpx

DEFAULT_FILE = "Night_Watch_Night_0.json"
DEFAULT_URL = "http://127.0.0.1:8000"


def compare_body(expected, actual, seq):
    errors = []
    for k, exp_v in expected.items():
        if k == "explanation":
            if not isinstance(actual.get("explanation"), str) or not actual.get("explanation"):
                errors.append(f"seq {seq}: explanation missing/empty")
            continue
        act_v = actual.get(k)
        if exp_v != act_v:
            errors.append(f"seq {seq} [{k}]: expected {json.dumps(exp_v)} != actual {json.dumps(act_v)}")
    return errors


async def run_replay(file_path=DEFAULT_FILE, base_url=DEFAULT_URL):
    with open(file_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    deliveries = data["deliveries"]
    waves = data.get("waves", [])
    print(f"Loaded night={data.get('night')} with {len(deliveries)} deliveries, waves={waves}")

    ooo_sets = [set(w["order"]) for w in waves if w.get("kind") == "ooo"]

    async with httpx.AsyncClient(base_url=base_url, timeout=10.0) as client:
        h = await client.get("/health")
        assert h.status_code == 200, f"Health check failed: {h.status_code}"
        print("Health OK")

        i = 0
        total_errors = []
        while i < len(deliveries):
            d = deliveries[i]
            seq = d["event"]["seq"]
            matched_wave = next((w for w in ooo_sets if seq in w), None)

            batch = [d]
            if matched_wave:
                j = i + 1
                while j < len(deliveries) and deliveries[j]["event"]["seq"] in matched_wave:
                    batch.append(deliveries[j])
                    j += 1

            if len(batch) > 1:
                print(f"Sending concurrent OOO batch seqs={[x['event']['seq'] for x in batch]}")
                tasks = [client.post("/decide", json=x["event"]) for x in batch]
                resps = await asyncio.gather(*tasks)
            else:
                resps = [await client.post("/decide", json=d["event"])]

            for item, resp in zip(batch, resps):
                eseq = item["event"]["seq"]
                exp_st = item["status"]
                exp_body = item["body"]
                act_st = resp.status_code
                act_body = resp.json()
                if act_st != exp_st:
                    total_errors.append(f"seq {eseq}: status expected {exp_st}, got {act_st} ({act_body})")
                else:
                    total_errors.extend(compare_body(exp_body, act_body, eseq))

            i += len(batch)

    if total_errors:
        print(f"\nFAILED with {len(total_errors)} mismatch(es):")
        for e in total_errors:
            print(" -", e)
        sys.exit(1)
    else:
        print(f"\nALL {len(deliveries)} DELIVERIES PASSED PERFECTLY!")


if __name__ == "__main__":
    fp = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_FILE
    url = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_URL
    asyncio.run(run_replay(fp, url))
