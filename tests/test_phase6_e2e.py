import os
import sys
import pytest
from fastapi.testclient import TestClient

if sys.platform.startswith("win"):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

sys.path.insert(0, os.path.abspath("."))

from backend.main import app
from backend.database.db import init_db

def test_full_copilot_e2e_pipeline():
    init_db()
    client = TestClient(app)

    # 1. System Status Check
    status_res = client.get("/api/status")
    assert status_res.status_code == 200
    status_data = status_res.json()
    assert status_data["sandbox_mode"] is True
    assert status_data["write_dry_run"] is True

    # 2. Run Seeder
    seeder_res = client.post("/api/seeder/run")
    assert seeder_res.status_code == 200
    seeder_data = seeder_res.json()
    assert seeder_data["success"] is True
    assert "999001" in seeder_data["seeded_toy_ids"]
    assert "999002" in seeder_data["seeded_toy_ids"]

    # 3. List CVs
    list_res = client.get("/api/cvs")
    assert list_res.status_code == 200
    cv_list = list_res.json()
    assert len(cv_list) >= 2
    cv_ids = [c["cv_id"] for c in cv_list]
    assert "999001" in cv_ids
    assert "999002" in cv_ids

    # 4. Detail for CV 1 (Complete)
    cv1_res = client.get("/api/cvs/999001")
    assert cv1_res.status_code == 200
    cv1_data = cv1_res.json()
    assert cv1_data["record"]["is_test_sandbox"] is True
    assert cv1_data["record"]["has_verified_backup"] is True
    assert cv1_data["record"]["has_conflicts"] is False
    assert len(cv1_data["mappings"]) > 0

    # 5. Detail for CV 2 (Conflict Scenario)
    cv2_res = client.get("/api/cvs/999002")
    assert cv2_res.status_code == 200
    cv2_data = cv2_res.json()
    assert cv2_data["record"]["has_conflicts"] is True
    assert cv2_data["record"]["conflict_count"] == 2

    # 6. Approve Field (Operator resolution of degree)
    approve_res = client.post(
        "/api/cvs/999002/approve",
        json={"field_key": "degree", "approved_value": "دکتری مهندسی شیمی (Ph.D.)"}
    )
    assert approve_res.status_code == 200
    approve_data = approve_res.json()
    assert approve_data["success"] is True
    assert approve_data["final_value"] == "دکتری مهندسی شیمی (Ph.D.)"

    # Verify resolution is saved
    cv2_updated = client.get("/api/cvs/999002").json()
    degree_mapping = next(m for m in cv2_updated["mappings"] if m["field_key"] == "degree")
    assert degree_mapping["comparison_state"] == "RESOLVED_BY_OPERATOR"
    assert degree_mapping["final_approved_value"] == "دکتری مهندسی شیمی (Ph.D.)"

    # 7. Dry-Run Injection
    inject_dry = client.post("/api/cvs/999001/inject", json={"dry_run": True})
    assert inject_dry.status_code == 200
    dry_data = inject_dry.json()
    assert dry_data["success"] is True
    assert dry_data["mode"] == "DRY_RUN"

    # 8. Live Sandbox Injection (Allowed because 999001 is a registered sandbox ID)
    inject_live = client.post("/api/cvs/999001/inject", json={"dry_run": False})
    assert inject_live.status_code == 200
    live_data = inject_live.json()
    assert live_data["success"] is True
    assert live_data["mode"] == "LIVE_WRITE"

    # 9. Zero-Risk Security Guard Test: Attempt mutation on live real applicant CV (e.g. 14051)
    unauthorized_inject = client.post("/api/cvs/14051/inject", json={"dry_run": False})
    assert unauthorized_inject.status_code == 403
    assert "سد قرنطینه" in unauthorized_inject.json()["detail"]

    # 10. Rollback Execution
    rollback_res = client.post("/api/cvs/999001/rollback")
    assert rollback_res.status_code == 200
    rollback_data = rollback_res.json()
    assert rollback_data["success"] is True
    assert "بازگردانده شدند" in rollback_data["message"]

    # 11. Audit Log Inspection
    audit_res = client.get("/api/audit")
    assert audit_res.status_code == 200
    logs = audit_res.json()
    assert len(logs) > 0
    actions = [l["action_type"] for l in logs]
    assert "OPERATOR_FIELD_APPROVAL" in actions

    # 12. Dashboard HTML Served
    dashboard_res = client.get("/")
    assert dashboard_res.status_code == 200
    assert "IranOilJob CV Copilot" in dashboard_res.text

    print("[SUCCESS] All Phase 6 End-to-End Tests Passed Flawlessly!")

if __name__ == "__main__":
    test_full_copilot_e2e_pipeline()
