"""Run on the robot host without importing a driver or interacting with hardware."""
import http.client
import json
import statistics
import sys
import time


def measure(port, instance, count=10):
    timings = []
    for sequence in range(count):
        values = list(range(sequence, sequence + 16))
        request = json.dumps({
            "protocolVersion": 2,
            "instanceId": instance,
            "sequence": sequence,
            "observations": {"probe": values},
        })
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
        try:
            start = time.perf_counter()
            connection.request("POST", "/infer", request, {"Content-Type": "application/json"})
            response = connection.getresponse()
            if response.status != 200:
                raise RuntimeError("CPU probe HTTP {}".format(response.status))
            result = json.loads(response.read(16384))
            timings.append(1000 * (time.perf_counter() - start))
        finally:
            connection.close()
        if (result.get("instanceId") != instance or result.get("sequence") != sequence
                or result.get("protocolVersion") != 2 or result.get("action") != {"values": []}
                or result.get("probe") != [v / 4 + 1 for v in values]):
            raise RuntimeError("Unexpected response to synthetic request {}".format(sequence))
    return {"count": count, "minMs": round(min(timings), 2), "maxMs": round(max(timings), 2),
            "medianMs": round(statistics.median(timings), 2)}


if __name__ == "__main__":
    print(json.dumps(measure(int(sys.argv[1]), sys.argv[2])))
