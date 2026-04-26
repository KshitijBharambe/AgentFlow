from __future__ import annotations

import argparse
import asyncio

from app.db import dispose_engine, session_factory
from app.models.db import ApiKey
from app.observability.setup import bootstrap_observability
from app.security.api_keys import generate_key


async def _seed_key(user_id: str, scopes: list[str]) -> str:
    issued = generate_key()
    async with session_factory()() as s, s.begin():
        s.add(ApiKey(key_hash=issued.key_hash, user_id=user_id, scopes=scopes))
    return issued.plaintext


def main() -> None:
    bootstrap_observability()
    parser = argparse.ArgumentParser(prog="agentflow")
    sub = parser.add_subparsers(dest="cmd", required=True)

    seed = sub.add_parser("seed-key", help="Issue a new API key (printed once)")
    seed.add_argument("--user-id", required=True)
    seed.add_argument("--scopes", nargs="*", default=[])

    args = parser.parse_args()

    async def _run() -> None:
        try:
            if args.cmd == "seed-key":
                key = await _seed_key(args.user_id, args.scopes)
                print(key)
        finally:
            await dispose_engine()

    asyncio.run(_run())


if __name__ == "__main__":
    main()
