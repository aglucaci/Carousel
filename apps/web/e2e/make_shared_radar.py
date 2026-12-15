"""Turn the e2e database into a server with users, for ``sharing.spec.ts``; prints their tokens as JSON.

Ana owns the radar ``escape`` with one run (the task-35 test scenario, ``tests/test_transfer.py``); Ben is on no radar.
Reads ``CAROUSEL_E2E_DATABASE_URL``, which must already be migrated (e2e/stack.py does that).
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tests"))

from sqlalchemy.orm import Session  # noqa: E402

from carousel import Radar  # noqa: E402
from carousel.api import access, services  # noqa: E402
from carousel.core.config import RadarConfig  # noqa: E402
from carousel.database import importer, postgres  # noqa: E402
from test_transfer import EMB, RADAR, SCAN, build  # noqa: E402


def main() -> int:
    engine = postgres.engine(os.environ["CAROUSEL_E2E_DATABASE_URL"])
    with tempfile.TemporaryDirectory() as d:
        db = Path(d) / "s.db"
        build(db)
        Radar(RadarConfig.model_validate(RADAR)).scan(as_of=SCAN.date(), observed_at=SCAN, store=db, connectors={},
                                                     embedder=EMB, top_n=5)
        importer.import_store(db, engine)
    with Session(engine) as s:
        tokens = {u: access.add_user(s, u, u.capitalize()) for u in ("ana", "ben")}
        services.upsert_radar(s, RadarConfig.model_validate(RADAR), owner_id="ana")
        s.commit()
    engine.dispose()
    print(json.dumps(tokens))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
