"""손목 장비 단독 시험. 중앙 서비스의 BLE 연결을 종료한 후 사용한다."""
import argparse
import asyncio
import json
from pathlib import Path
import struct
from time import monotonic

from rear_integration import OBJECTS


async def bench(args, settings):
    from bleak import BleakClient, BleakScanner

    device = await BleakScanner.find_device_by_filter(
        lambda dev, adv: (dev.address.lower() == args.address.lower()) if args.address
        else settings["ble_service"] in adv.service_uuids
        or "RearAlert-Wrist" in (dev.name, adv.local_name), timeout=8)
    if device is None:
        raise SystemExit("TEST: 손목 모듈을 찾지 못했습니다.")
    left = args.level if args.side in ("left", "both") else 0
    right = args.level if args.side in ("right", "both") else 0
    icon = OBJECTS.index(args.object)
    characteristic = settings["ble_characteristic"]

    async with BleakClient(device, timeout=8) as client:
        started = monotonic()
        try:
            for sequence in range(9):
                event = sequence == 0 or (args.repeat_id and sequence == 2)
                payload = struct.pack("<BHHBBBBBBHH", 0xA1, sequence, 1, left, right,
                                      left if event else 0, right if event else 0,
                                      icon, int(event), 0, 1200)
                await client.write_gatt_char(characteristic, payload, response=True)
                await asyncio.sleep(.2)
        finally:
            await client.write_gatt_char(characteristic, bytes([0, 0]), response=True)
    result = {"mode": "TEST", "side": args.side, "object": args.object,
              "level": args.level, "repeat_id": args.repeat_id,
              "elapsed_s": monotonic() - started}
    with args.log.open("a", encoding="utf-8") as file:
        print(json.dumps(result), file=file)
    print(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--side", choices=("left", "right", "both"), required=True)
    parser.add_argument("--object", choices=OBJECTS, default="unknown")
    parser.add_argument("--level", type=int, choices=(1, 2, 3), default=1)
    parser.add_argument("--address")
    parser.add_argument("--repeat-id", action="store_true")
    parser.add_argument("--log", type=Path, default=Path("wrist-bench.jsonl"))
    parser.add_argument("--settings", type=Path, default=Path(__file__).with_name("settings.json"))
    args = parser.parse_args()
    asyncio.run(bench(args, json.loads(args.settings.read_text())))


if __name__ == "__main__":
    main()
