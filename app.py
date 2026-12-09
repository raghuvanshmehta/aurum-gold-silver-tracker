import csv
import io
import os
import sys
from flask import Flask, Response, jsonify, request, render_template
from rate_manager import RateManager
from domestic_manager import DomesticRateManager
from config import GOLD_API_KEY, CACHE_TTL_SECONDS, DB_PATH
import database

def create_app(api_key: str = GOLD_API_KEY, cache_ttl: int = CACHE_TTL_SECONDS, db_path: str = DB_PATH) -> Flask:
    app = Flask(__name__)
    
    # Initialize SQLite schema
    database.init_db(db_path)

    # Initialize rate manager
    manager = RateManager(api_key=api_key, cache_ttl=cache_ttl, db_path=db_path)
    app.rate_manager = manager

    # Initialize domestic rate manager (IBJA data via India API)
    domestic_manager = DomesticRateManager(db_path=db_path)
    app.domestic_manager = domestic_manager

    @app.after_request
    def _set_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
        return response

    def _csv_safe(val):
        if isinstance(val, str) and val and val[0] in ("=", "+", "-", "@", "\t", "\r"):
            return f"'{val}"
        return val

    def _handle_manager_call(force: bool = False):
        try:
            rates = manager.get_rates(force=force)
            try:
                rates["domestic"] = domestic_manager.get_rates(force=force)
            except Exception:
                rates["domestic"] = None
            return jsonify({
                "success": True,
                "data": rates
            }), 200
        except ValueError as e:
            return jsonify({
                "success": False,
                "error": str(e),
                "code": "CONFIG_ERROR"
            }), 400
        except PermissionError as e:
            return jsonify({
                "success": False,
                "error": str(e),
                "code": "AUTH_ERROR"
            }), 401
        except ConnectionError as e:
            return jsonify({
                "success": False,
                "error": str(e),
                "code": "NETWORK_ERROR"
            }), 503
        except RuntimeError as e:
            err_msg = str(e)
            if "Rate limit" in err_msg:
                return jsonify({
                    "success": False,
                    "error": err_msg,
                    "code": "RATE_LIMITED"
                }), 429
            return jsonify({
                "success": False,
                "error": err_msg,
                "code": "UPSTREAM_ERROR"
            }), 502
        except Exception:
            return jsonify({
                "success": False,
                "error": "An unexpected internal error occurred.",
                "code": "SERVER_ERROR"
            }), 500

    @app.route("/api/rates", methods=["GET"])
    def get_rates():
        force = request.args.get("refresh", "").lower() in ("true", "1")
        return _handle_manager_call(force=force)

    @app.route("/api/rates/refresh", methods=["POST"])
    def refresh_rates():
        return _handle_manager_call(force=True)

    @app.route("/api/domestic", methods=["GET"])
    def get_domestic_rates():
        force = request.args.get("refresh", "").lower() in ("true", "1")
        try:
            d_rates = domestic_manager.get_rates(force=force)
            return jsonify({
                "success": True,
                "data": d_rates
            }), 200
        except Exception as e:
            return jsonify({
                "success": False,
                "error": str(e),
                "code": "DOMESTIC_UPSTREAM_ERROR"
            }), 502

    @app.route("/api/domestic/refresh", methods=["POST"])
    def refresh_domestic_rates():
        try:
            d_rates = domestic_manager.get_rates(force=True)
            return jsonify({
                "success": True,
                "data": d_rates
            }), 200
        except Exception as e:
            return jsonify({
                "success": False,
                "error": str(e),
                "code": "DOMESTIC_UPSTREAM_ERROR"
            }), 502

    def _parse_history_params():
        source = request.args.get("source", "spot").strip().lower()
        if source not in ("spot", "domestic"):
            return None, (jsonify({
                "success": False,
                "error": "Invalid source. Allowed values: 'domestic', 'spot'",
                "code": "VALIDATION_ERROR"
            }), 400)

        raw_metal = request.args.get("metal", "XAU").strip().lower()
        if raw_metal in ("xau", "gold"):
            spot_metal, dom_metal = "XAU", "gold"
        elif raw_metal in ("xag", "silver"):
            spot_metal, dom_metal = "XAG", "silver"
        else:
            return None, (jsonify({
                "success": False,
                "error": "Invalid metal. Allowed values: 'gold'/'XAU', 'silver'/'XAG'",
                "code": "VALIDATION_ERROR"
            }), 400)

        raw_purity = request.args.get("purity", "").strip().upper()
        if spot_metal == "XAU":
            purity = raw_purity or "24K"
            if purity not in ("24K", "22K", "18K"):
                return None, (jsonify({
                    "success": False,
                    "error": "Invalid gold purity. Allowed values: '24K', '22K', '18K'",
                    "code": "VALIDATION_ERROR"
                }), 400)
            spot_purity = dom_purity = purity
        else:
            if raw_purity not in ("", "STANDARD", "999"):
                return None, (jsonify({
                    "success": False,
                    "error": "Invalid silver purity. Allowed values: '999', 'Standard'",
                    "code": "VALIDATION_ERROR"
                }), 400)
            spot_purity, dom_purity = "Standard", "999"

        range_arg = request.args.get("range")
        days = None
        range_label = "all"
        if range_arg is not None:
            r = range_arg.strip().lower()
            range_map = {"7d": 7, "7": 7, "30d": 30, "30": 30, "90d": 90, "90": 90, "all": None}
            if r not in range_map:
                return None, (jsonify({
                    "success": False,
                    "error": "Invalid range. Allowed values: '7d', '30d', '90d', 'all'",
                    "code": "VALIDATION_ERROR"
                }), 400)
            days = range_map[r]
            limit = None
            range_label = f"{days}d" if days is not None else "all"
        else:
            try:
                limit = int(request.args.get("limit", "50"))
                limit = max(1, min(limit, 500))
            except ValueError:
                return None, (jsonify({
                    "success": False,
                    "error": "Invalid limit parameter. Must be an integer.",
                    "code": "VALIDATION_ERROR"
                }), 400)

        return {
            "source": source,
            "spot_metal": spot_metal,
            "dom_metal": dom_metal,
            "spot_purity": spot_purity,
            "dom_purity": dom_purity,
            "days": days,
            "limit": limit,
            "range_label": range_label,
        }, None

    @app.route("/api/history", methods=["GET"])
    def get_history():
        params, err_resp = _parse_history_params()
        if err_resp:
            return err_resp

        source = params["source"]
        if source == "domestic":
            history = domestic_manager.get_history(
                metal=params["dom_metal"], purity=params["dom_purity"], limit=params["limit"], days=params["days"]
            )
        else:
            history = manager.get_history(
                metal=params["spot_metal"], purity=params["spot_purity"], limit=params["limit"], days=params["days"]
            )

        compare_flag = request.args.get("compare", "").strip().lower() in ("1", "true", "yes")
        if compare_flag:
            dom_hist = history if source == "domestic" else domestic_manager.get_history(
                metal=params["dom_metal"], purity=params["dom_purity"], limit=params["limit"], days=params["days"]
            )
            spot_hist = history if source == "spot" else manager.get_history(
                metal=params["spot_metal"], purity=params["spot_purity"], limit=params["limit"], days=params["days"]
            )

            # Match strictly on exact calendar dates (latest entry per date); never interpolate
            dom_by_date = {}
            for s in dom_hist["snapshots"]:
                d_key = s.get("date") or str(s.get("timestamp", ""))[:10]
                if d_key:
                    dom_by_date[d_key] = s

            spot_by_date = {}
            for s in spot_hist["snapshots"]:
                d_key = str(s.get("timestamp", ""))[:10]
                if d_key:
                    spot_by_date[d_key] = s

            shared_dates = sorted(set(dom_by_date.keys()) & set(spot_by_date.keys()))
            points = []
            for d_key in shared_dates:
                d_snap = dom_by_date[d_key]
                s_snap = spot_by_date[d_key]
                d_price = float(d_snap["price_per_gram"])
                s_price = float(s_snap["price_per_gram"])
                points.append({
                    "date": d_key,
                    "domestic_price": d_price,
                    "domestic_session": d_snap.get("session"),
                    "spot_price": s_price,
                    "diff_inr": round(d_price - s_price, 2)
                })

            history["comparison"] = {
                "available": len(points) >= 1,
                "reason": None if points else "No overlapping calendar dates exist between Domestic IBJA and International Spot snapshots in this range.",
                "points": points
            }

        return jsonify({
            "success": True,
            "data": history
        }), 200

    @app.route("/api/history/export", methods=["GET"])
    def export_history_csv():
        params, err_resp = _parse_history_params()
        if err_resp:
            return err_resp

        source = params["source"]
        if source == "domestic":
            history = domestic_manager.get_history(
                metal=params["dom_metal"], purity=params["dom_purity"], limit=params["limit"], days=params["days"]
            )
            source_label = "Indian Domestic (IBJA)"
        else:
            history = manager.get_history(
                metal=params["spot_metal"], purity=params["spot_purity"], limit=params["limit"], days=params["days"]
            )
            source_label = "International Spot"

        snapshots = history.get("snapshots", [])
        if not snapshots:
            return jsonify({
                "success": False,
                "error": "No historical records available for the selected filters.",
                "code": "NO_DATA"
            }), 404

        is_gold = params["spot_metal"] == "XAU"
        output = io.StringIO()
        writer = csv.writer(output)

        if is_gold:
            writer.writerow([
                "Date", "Timestamp", "Source", "Metal", "Purity",
                "Price per gram (INR)", "Price per 10 grams (INR)", "Price per tola (INR)", "Session"
            ])
            for s in snapshots:
                ts = s.get("timestamp", "")
                date_val = s.get("date") or (str(ts)[:10] if ts else "")
                per_10g = s.get("price_per_unit") if (source == "domestic" and s.get("unit") == "10 grams") else ""
                session_val = (s.get("session") or "") if source == "domestic" else ""
                writer.writerow([
                    _csv_safe(date_val),
                    _csv_safe(ts),
                    source_label,
                    "Gold",
                    _csv_safe(s.get("purity", params["spot_purity"])),
                    s.get("price_per_gram", ""),
                    per_10g,
                    "",
                    _csv_safe(session_val),
                ])
            filename = f"gold-{params['spot_purity'].lower()}-{source}-{params['range_label']}.csv"
        else:
            writer.writerow([
                "Date", "Timestamp", "Source", "Metal",
                "Price per gram (INR)", "Price per 10 grams (INR)", "Price per tola (INR)",
                "Price per kilogram (INR)", "Session"
            ])
            for s in snapshots:
                ts = s.get("timestamp", "")
                date_val = s.get("date") or (str(ts)[:10] if ts else "")
                per_kg = s.get("price_per_unit") if (source == "domestic" and s.get("unit") == "1 kg") else ""
                session_val = (s.get("session") or "") if source == "domestic" else ""
                writer.writerow([
                    _csv_safe(date_val),
                    _csv_safe(ts),
                    source_label,
                    "Silver",
                    s.get("price_per_gram", ""),
                    "",
                    "",
                    per_kg,
                    _csv_safe(session_val),
                ])
            filename = f"silver-{source}-{params['range_label']}.csv"

        return Response(
            output.getvalue(),
            status=200,
            mimetype="text/csv",
            headers={
                "Content-Type": "text/csv; charset=utf-8",
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )

    @app.route("/api/alerts", methods=["GET"])
    def get_alerts():
        status = request.args.get("status")
        if status and status not in ("active", "triggered"):
            return jsonify({
                "success": False,
                "error": "Invalid status filter. Allowed values: 'active', 'triggered'",
                "code": "VALIDATION_ERROR"
            }), 400
        alerts = database.get_alerts(status=status, db_path=db_path)
        return jsonify({
            "success": True,
            "data": alerts
        }), 200

    @app.route("/api/alerts", methods=["POST"])
    def create_alert():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({
                "success": False,
                "error": "Request body must be a valid JSON object",
                "code": "VALIDATION_ERROR"
            }), 400

        metal = str(body.get("metal", "")).strip().lower()
        if metal in ("xau", "gold"):
            metal = "gold"
        elif metal in ("xag", "silver"):
            metal = "silver"
        else:
            return jsonify({
                "success": False,
                "error": "Invalid metal. Must be 'gold' or 'silver'",
                "code": "VALIDATION_ERROR"
            }), 400

        purity = str(body.get("purity", "")).strip().upper()
        if metal == "gold":
            if purity not in ("24K", "22K", "18K"):
                return jsonify({
                    "success": False,
                    "error": "Invalid purity for gold. Must be '24K', '22K', or '18K'",
                    "code": "VALIDATION_ERROR"
                }), 400
        else:
            purity = "Standard"

        condition = str(body.get("condition", "")).strip().lower()
        if condition in ("above", "greater", ">", ">="):
            condition = "above"
        elif condition in ("below", "less", "<", "<="):
            condition = "below"
        else:
            return jsonify({
                "success": False,
                "error": "Invalid condition. Must be 'above' or 'below'",
                "code": "VALIDATION_ERROR"
            }), 400

        raw_target = body.get("target_price")
        if raw_target is None or raw_target == "":
            return jsonify({
                "success": False,
                "error": "Target price is required",
                "code": "VALIDATION_ERROR"
            }), 400

        try:
            target_price = float(raw_target)
            if target_price <= 0 or target_price != target_price or target_price == float('inf'):
                raise ValueError()
            target_price = round(target_price, 2)
        except (ValueError, TypeError):
            return jsonify({
                "success": False,
                "error": "Target price must be a valid positive number in INR",
                "code": "VALIDATION_ERROR"
            }), 400

        alert = database.create_alert(
            metal=metal,
            purity=purity,
            condition=condition,
            target_price=target_price,
            db_path=db_path
        )
        return jsonify({
            "success": True,
            "data": alert,
            "message": "Alert created successfully"
        }), 201

    @app.route("/api/alerts/<int:alert_id>", methods=["DELETE"])
    def delete_alert(alert_id: int):
        deleted = database.delete_alert(alert_id, db_path=db_path)
        if not deleted:
            return jsonify({
                "success": False,
                "error": "Alert not found",
                "code": "NOT_FOUND"
            }), 404
        return jsonify({
            "success": True,
            "message": "Alert deleted successfully"
        }), 200

    @app.route("/", methods=["GET"])
    def index():
        return render_template("index.html")

    @app.route("/api/health", methods=["GET"])
    def health_check():
        return jsonify({
            "status": "healthy",
            "service": "Gold & Silver Rate Tracker for India",
            "provider": "goldApi.dev"
        }), 200

    return app

# Instantiate production app when not running automated test suites
app = None
if "pytest" not in sys.modules and not os.getenv("PYTEST_CURRENT_TEST"):
    try:
        app = create_app()
    except Exception:
        app = None

if __name__ == "__main__":
    if app is None:
        app = create_app()
    port = int(os.getenv("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
