import json
import sys
import traceback
from datetime import datetime
from typing import List, Dict, Any, Optional
from collections import deque

# Thread-safe in-memory log buffer (stores last 300 logs)
_LOG_BUFFER = deque(maxlen=300)

class SystemLogger:
    """
    Centralized event and error logger for real-time console monitoring in UI.
    Safely handles UTF-8 characters across any Windows terminal encoding.
    """
    @staticmethod
    def _add_log(level: str, message: str, module: str = "SYSTEM", details: Optional[Dict[str, Any]] = None):
        entry = {
            "id": len(_LOG_BUFFER) + 1,
            "timestamp": datetime.now().strftime("%H:%M:%S"),
            "level": level.upper(),
            "module": module,
            "message": message,
            "details": details or {}
        }
        _LOG_BUFFER.append(entry)
        
        # Safely log to stdout without crashing on non-UTF8 Windows console
        prefix = f"[{entry['timestamp']}] [{entry['level']}] [{entry['module']}]"
        try:
            print(f"{prefix} {message}")
        except Exception:
            try:
                # Fallback to safe ascii representation if terminal charset is cp1252
                safe_msg = message.encode("ascii", errors="replace").decode("ascii")
                print(f"{prefix} {safe_msg}")
            except Exception:
                pass

    @staticmethod
    def info(message: str, module: str = "SYSTEM", details: Optional[Dict[str, Any]] = None):
        SystemLogger._add_log("INFO", message, module, details)

    @staticmethod
    def success(message: str, module: str = "SUCCESS", details: Optional[Dict[str, Any]] = None):
        SystemLogger._add_log("SUCCESS", message, module, details)

    @staticmethod
    def warning(message: str, module: str = "WARNING", details: Optional[Dict[str, Any]] = None):
        SystemLogger._add_log("WARNING", message, module, details)

    @staticmethod
    def error(message: str, module: str = "ERROR", details: Optional[Dict[str, Any]] = None, exc: Optional[Exception] = None):
        det = details or {}
        if exc:
            det["error_type"] = type(exc).__name__
            det["error_str"] = str(exc)
            det["traceback"] = traceback.format_exc()
        SystemLogger._add_log("ERROR", message, module, det)

    @staticmethod
    def get_recent_logs(limit: int = 50, level: Optional[str] = None) -> List[Dict[str, Any]]:
        logs = list(_LOG_BUFFER)
        if level and level.upper() != "ALL":
            logs = [l for l in logs if l["level"] == level.upper()]
        return logs[-limit:]

    @staticmethod
    def clear():
        _LOG_BUFFER.clear()
