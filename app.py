import csv
import io
import os
import sqlite3
from datetime import date, datetime, timedelta
from functools import wraps

from flask import (
    Flask, Response, flash, g, redirect, render_template,
    request, session, url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-only-change-me")

DATABASE = os.path.join(os.path.dirname(__file__), "tracker.db")
ROLES = ("admin", "technician", "requester")
STATUSES = ("New", "In Progress", "On Hold", "Complete", "Cancelled")
PRIORITIES = ("Low", "Normal", "High", "Urgent")
CATEGORIES = ("HVAC", "Electrical", "Plumbing", "Door Access", "IT / Network",
              "Furniture", "Cleaning", "Other")

# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------

def get_db():
    """One SQLite connection per request, rows accessible by column name."""
    if "db" not in g:
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db

@app.teardown_appcontext
def close_db(exception=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()

def init_db():
    """Create tables if needed and seed demo data on first run."""
    db = sqlite3.connect(DATABASE)
    db.row_factory = sqlite3.Row
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            display_name TEXT NOT NULL,
            role TEXT NOT NULL CHECK (role IN ('admin','technician','requester'))
        );
        CREATE TABLE IF NOT EXISTS buildings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            address TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS rooms (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            building_id INTEGER NOT NULL REFERENCES buildings(id),
            room_number TEXT NOT NULL,
            room_type TEXT DEFAULT 'Office',
            department TEXT DEFAULT '',
            capacity INTEGER DEFAULT 0,
            UNIQUE (building_id, room_number)
        );
        CREATE TABLE IF NOT EXISTS assets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            room_id INTEGER NOT NULL REFERENCES rooms(id),
            asset_tag TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            category TEXT DEFAULT 'Other',
            status TEXT DEFAULT 'In Service'
        );
        CREATE TABLE IF NOT EXISTS work_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            description TEXT DEFAULT '',
            category TEXT NOT NULL DEFAULT 'Other',
            priority TEXT NOT NULL DEFAULT 'Normal',
            status TEXT NOT NULL DEFAULT 'New',
            room_id INTEGER REFERENCES rooms(id),
            asset_id INTEGER REFERENCES assets(id),
            requester_id INTEGER NOT NULL REFERENCES users(id),
            assignee_id INTEGER REFERENCES users(id),
            due_date TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            completed_at TEXT
        );
        CREATE TABLE IF NOT EXISTS comments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            work_order_id INTEGER NOT NULL REFERENCES work_orders(id),
            user_id INTEGER NOT NULL REFERENCES users(id),
            body TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER REFERENCES users(id),
            action TEXT NOT NULL,
            details TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );
        """
    )
    if db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        seed(db)
    db.commit()
    db.close()

def seed(db):
    """Demo users, buildings, rooms, assets, and work orders (all fictional)."""
    users = [
        ("admin", "admin123", "Alex Admin", "admin"),
        ("tech", "tech123", "Taylor Technician", "technician"),
        ("requester", "request123", "Riley Requester", "requester"),
    ]
    for username, password, name, role in users:
        db.execute(
            "INSERT INTO users (username, password_hash, display_name, role)"
            " VALUES (?, ?, ?, ?)",
            (username, generate_password_hash(password), name, role),
        )

    buildings = [
        ("ENG", "Engineering Hall", "100 Campus Drive"),
        ("LIB", "Education Library", "200 Library Way"),
        ("SCI", "Science Building", "300 Research Road"),
        ("ADM", "Administration Building", "400 University Avenue"),
    ]
    building_ids = {}
    for code, name, address in buildings:
        cur = db.execute(
            "INSERT INTO buildings (code, name, address) VALUES (?, ?, ?)",
            (code, name, address),
        )
        building_ids[code] = cur.lastrowid

    rooms = [
        ("ENG", "101", "Classroom", "Engineering", 60),
        ("ENG", "204", "Lab", "Engineering", 24),
        ("LIB", "110", "Reading Room", "Libraries", 80),
        ("LIB", "205", "Office", "Libraries", 4),
        ("SCI", "118", "Lab", "Chemistry", 30),
        ("ADM", "310", "Office", "Business Affairs", 6),
    ]
    room_ids = {}
    for code, number, room_type, dept, capacity in rooms:
        cur = db.execute(
            "INSERT INTO rooms (building_id, room_number, room_type,"
            " department, capacity) VALUES (?, ?, ?, ?, ?)",
            (building_ids[code], number, room_type, dept, capacity),
        )
        room_ids[(code, number)] = cur.lastrowid

    assets = [
        (("ENG", "101"), "AST-1001", "Ceiling projector", "IT / Network"),
        (("ENG", "204"), "AST-1002", "Fume hood", "HVAC"),
        (("LIB", "110"), "AST-1003", "Card reader - main entry", "Door Access"),
        (("SCI", "118"), "AST-1004", "Air handler unit 3", "HVAC"),
        (("ADM", "310"), "AST-1005", "Network switch", "IT / Network"),
    ]
    asset_ids = {}
    for room_key, tag, name, category in assets:
        cur = db.execute(
            "INSERT INTO assets (room_id, asset_tag, name, category)"
            " VALUES (?, ?, ?, ?)",
            (room_ids[room_key], tag, name, category),
        )
        asset_ids[tag] = cur.lastrowid

    now = datetime.now()
    orders = [
        # title, category, priority, status, room, asset, due offset days
        ("Projector lamp burned out", "IT / Network", "High", "New",
         ("ENG", "101"), "AST-1001", 2),
        ("Card reader rejecting valid badges", "Door Access", "Urgent",
         "In Progress", ("LIB", "110"), "AST-1003", 1),
        ("Lab too warm in afternoons", "HVAC", "Normal", "New",
         ("SCI", "118"), "AST-1004", 5),
        ("Replace flickering light fixture", "Electrical", "Low", "On Hold",
         ("ADM", "310"), None, 10),
        ("Fume hood inspection due", "HVAC", "Normal", "Complete",
         ("ENG", "204"), "AST-1002", -1),
    ]
    for title, category, priority, status, room_key, tag, due_offset in orders:
        created = now - timedelta(days=3)
        completed = now.isoformat(timespec="seconds") if status == "Complete" else None
        db.execute(
            "INSERT INTO work_orders (title, description, category, priority,"
            " status, room_id, asset_id, requester_id, assignee_id, due_date,"
            " created_at, updated_at, completed_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 3, 2, ?, ?, ?, ?)",
            (title, "Seeded demo work order.", category, priority, status,
             room_ids[room_key], asset_ids.get(tag),
             (date.today() + timedelta(days=due_offset)).isoformat(),
             created.isoformat(timespec="seconds"),
             now.isoformat(timespec="seconds"), completed),
        )

def audit(db, user_id, action, details=""):
    db.execute(
        "INSERT INTO audit_log (user_id, action, details, created_at)"
        " VALUES (?, ?, ?, ?)",
        (user_id, action, details, datetime.now().isoformat(timespec="seconds")),
    )

# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------

def current_user():
    user_id = session.get("user_id")
    if user_id is None:
        return None
    return get_db().execute(
        "SELECT * FROM users WHERE id = ?", (user_id,)
    ).fetchone()

@app.context_processor
def inject_user():
    return {"user": current_user()}

def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if session.get("user_id") is None:
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped

def role_required(*roles):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            user = current_user()
            if user is None:
                return redirect(url_for("login"))
            if user["role"] not in roles:
                flash("You do not have permission for that page.", "warning")
                return redirect(url_for("dashboard"))
            return view(*args, **kwargs)
        return wrapped
    return decorator

# ---------------------------------------------------------------------------
# Auth routes
# ---------------------------------------------------------------------------

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = get_db().execute(
            "SELECT * FROM users WHERE username = ?", (username,)
        ).fetchone()
        if user is not None and check_password_hash(user["password_hash"], password):
            session.clear()
            session["user_id"] = user["id"]
            db = get_db()
            audit(db, user["id"], "login", user["username"])
            db.commit()
            return redirect(url_for("dashboard"))
        flash("Invalid username or password.", "danger")
    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

@app.route("/")
@login_required
def dashboard():
    db = get_db()
    counts = {
        row["status"]: row["n"]
        for row in db.execute(
            "SELECT status, COUNT(*) AS n FROM work_orders GROUP BY status"
        )
    }
    overdue = db.execute(
        "SELECT COUNT(*) AS n FROM work_orders"
        " WHERE due_date < ? AND status NOT IN ('Complete', 'Cancelled')",
        (date.today().isoformat(),),
    ).fetchone()["n"]
    by_building = db.execute(
        "SELECT b.code, b.name, COUNT(w.id) AS open_orders"
        " FROM buildings b"
        " LEFT JOIN rooms r ON r.building_id = b.id"
        " LEFT JOIN work_orders w ON w.room_id = r.id"
        "   AND w.status NOT IN ('Complete', 'Cancelled')"
        " GROUP BY b.id ORDER BY open_orders DESC, b.code"
    ).fetchall()
    recent = db.execute(
        "SELECT w.*, u.display_name AS requester_name"
        " FROM work_orders w JOIN users u ON u.id = w.requester_id"
        " ORDER BY w.updated_at DESC LIMIT 8"
    ).fetchall()
    totals = {
        "buildings": db.execute("SELECT COUNT(*) FROM buildings").fetchone()[0],
        "rooms": db.execute("SELECT COUNT(*) FROM rooms").fetchone()[0],
        "assets": db.execute("SELECT COUNT(*) FROM assets").fetchone()[0],
    }
    return render_template(
        "dashboard.html", counts=counts, overdue=overdue,
        by_building=by_building, recent=recent, totals=totals,
        statuses=STATUSES,
    )

# ---------------------------------------------------------------------------
# Space inventory: buildings, rooms, assets
# ---------------------------------------------------------------------------

@app.route("/buildings", methods=["GET", "POST"])
@login_required
def buildings():
    db = get_db()
    user = current_user()
    if request.method == "POST":
        if user["role"] != "admin":
            flash("Only admins can add buildings.", "warning")
            return redirect(url_for("buildings"))
        code = request.form.get("code", "").strip().upper()
        name = request.form.get("name", "").strip()
        address = request.form.get("address", "").strip()
        if not code or not name:
            flash("Building code and name are required.", "danger")
        else:
            try:
                db.execute(
                    "INSERT INTO buildings (code, name, address) VALUES (?, ?, ?)",
                    (code, name, address),
                )
                audit(db, user["id"], "create_building", f"{code} {name}")
                db.commit()
                flash(f"Building {code} added.", "success")
            except sqlite3.IntegrityError:
                flash("That building code already exists.", "danger")
        return redirect(url_for("buildings"))
    rows = db.execute(
        "SELECT b.*, COUNT(r.id) AS room_count FROM buildings b"
        " LEFT JOIN rooms r ON r.building_id = b.id"
        " GROUP BY b.id ORDER BY b.code"
    ).fetchall()
    return render_template("buildings.html", buildings=rows)


@app.route("/rooms", methods=["GET", "POST"])
@login_required
def rooms():
    db = get_db()
    user = current_user()
    if request.method == "POST":
        if user["role"] not in ("admin", "technician"):
            flash("Only admins and technicians can add rooms.", "warning")
            return redirect(url_for("rooms"))
        try:
            db.execute(
                "INSERT INTO rooms (building_id, room_number, room_type,"
                " department, capacity) VALUES (?, ?, ?, ?, ?)",
                (request.form["building_id"],
                 request.form.get("room_number", "").strip(),
                 request.form.get("room_type", "Office").strip(),
                 request.form.get("department", "").strip(),
                 request.form.get("capacity") or 0),
            )
            audit(db, user["id"], "create_room",
                  request.form.get("room_number", ""))
            db.commit()
            flash("Room added.", "success")
        except sqlite3.IntegrityError:
            flash("That room already exists in the building.", "danger")
        return redirect(url_for("rooms"))
    search = request.args.get("q", "").strip()
    sql = (
        "SELECT r.*, b.code AS building_code, b.name AS building_name"
        " FROM rooms r JOIN buildings b ON b.id = r.building_id"
    )
    params = []
    if search:
        sql += " WHERE r.room_number LIKE ? OR r.department LIKE ? OR b.name LIKE ?"
        params = [f"%{search}%"] * 3
    sql += " ORDER BY b.code, r.room_number"
    rows = db.execute(sql, params).fetchall()
    building_rows = db.execute("SELECT * FROM buildings ORDER BY code").fetchall()
    return render_template(
        "rooms.html", rooms=rows, buildings=building_rows, search=search)


@app.route("/assets", methods=["GET", "POST"])
@login_required
def assets():
    db = get_db()
    user = current_user()
    if request.method == "POST":
        if user["role"] not in ("admin", "technician"):
            flash("Only admins and technicians can add assets.", "warning")
            return redirect(url_for("assets"))
        try:
            db.execute(
                "INSERT INTO assets (room_id, asset_tag, name, category, status)"
                " VALUES (?, ?, ?, ?, ?)",
                (request.form["room_id"],
                 request.form.get("asset_tag", "").strip(),
                 request.form.get("name", "").strip(),
                 request.form.get("category", "Other"),
                 request.form.get("status", "In Service")),
            )
            audit(db, user["id"], "create_asset",
                  request.form.get("asset_tag", ""))
            db.commit()
            flash("Asset added.", "success")
        except sqlite3.IntegrityError:
            flash("That asset tag already exists.", "danger")
        return redirect(url_for("assets"))
    rows = db.execute(
        "SELECT a.*, b.code AS building_code, r.room_number"
        " FROM assets a JOIN rooms r ON r.id = a.room_id"
        " JOIN buildings b ON b.id = r.building_id"
        " ORDER BY a.asset_tag"
    ).fetchall()
    room_rows = db.execute(
        "SELECT r.id, b.code, r.room_number FROM rooms r"
        " JOIN buildings b ON b.id = r.building_id ORDER BY b.code, r.room_number"
    ).fetchall()
    return render_template(
        "assets.html", assets=rows, rooms=room_rows, categories=CATEGORIES)

# ---------------------------------------------------------------------------
# Work orders
# ---------------------------------------------------------------------------

WORK_ORDER_SELECT = """
    SELECT w.*,
           b.code AS building_code, r.room_number,
           a.asset_tag, a.name AS asset_name,
           req.display_name AS requester_name,
           asg.display_name AS assignee_name
    FROM work_orders w
    LEFT JOIN rooms r ON r.id = w.room_id
    LEFT JOIN buildings b ON b.id = r.building_id
    LEFT JOIN assets a ON a.id = w.asset_id
    JOIN users req ON req.id = w.requester_id
    LEFT JOIN users asg ON asg.id = w.assignee_id
"""


@app.route("/work-orders")
@login_required
def work_orders():
    db = get_db()
    status = request.args.get("status", "")
    priority = request.args.get("priority", "")
    search = request.args.get("q", "").strip()
    sql = WORK_ORDER_SELECT + " WHERE 1 = 1"
    params = []
    if status in STATUSES:
        sql += " AND w.status = ?"
        params.append(status)
    if priority in PRIORITIES:
        sql += " AND w.priority = ?"
        params.append(priority)
    if search:
        sql += " AND (w.title LIKE ? OR w.description LIKE ?)"
        params += [f"%{search}%", f"%{search}%"]
    sql += (" ORDER BY CASE w.priority WHEN 'Urgent' THEN 0 WHEN 'High' THEN 1"
            " WHEN 'Normal' THEN 2 ELSE 3 END, w.due_date, w.id DESC")
    rows = db.execute(sql, params).fetchall()
    return render_template(
        "work_orders.html", orders=rows, statuses=STATUSES,
        priorities=PRIORITIES, status=status, priority=priority, search=search)


@app.route("/work-orders/new", methods=["GET", "POST"])
@login_required
def new_work_order():
    db = get_db()
    user = current_user()
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        if not title:
            flash("A title is required.", "danger")
            return redirect(url_for("new_work_order"))
        now = datetime.now().isoformat(timespec="seconds")
        cur = db.execute(
            "INSERT INTO work_orders (title, description, category, priority,"
            " status, room_id, asset_id, requester_id, assignee_id, due_date,"
            " created_at, updated_at)"
            " VALUES (?, ?, ?, ?, 'New', ?, ?, ?, ?, ?, ?, ?)",
            (title, request.form.get("description", "").strip(),
             request.form.get("category", "Other"),
             request.form.get("priority", "Normal"),
             request.form.get("room_id") or None,
             request.form.get("asset_id") or None,
             user["id"], request.form.get("assignee_id") or None,
             request.form.get("due_date") or None, now, now),
        )
        audit(db, user["id"], "create_work_order", f"#{cur.lastrowid} {title}")
        db.commit()
        flash("Work order created.", "success")
        return redirect(url_for("work_order_detail", order_id=cur.lastrowid))
    room_rows = db.execute(
        "SELECT r.id, b.code, r.room_number FROM rooms r"
        " JOIN buildings b ON b.id = r.building_id ORDER BY b.code, r.room_number"
    ).fetchall()
    asset_rows = db.execute(
        "SELECT id, asset_tag, name FROM assets ORDER BY asset_tag").fetchall()
    technicians = db.execute(
        "SELECT id, display_name FROM users"
        " WHERE role IN ('technician', 'admin') ORDER BY display_name"
    ).fetchall()
    return render_template(
        "new_work_order.html", rooms=room_rows, assets=asset_rows,
        technicians=technicians, categories=CATEGORIES, priorities=PRIORITIES)


@app.route("/work-orders/<int:order_id>", methods=["GET", "POST"])
@login_required
def work_order_detail(order_id):
    db = get_db()
    user = current_user()
    order = db.execute(
        WORK_ORDER_SELECT + " WHERE w.id = ?", (order_id,)).fetchone()
    if order is None:
        flash("Work order not found.", "danger")
        return redirect(url_for("work_orders"))

    if request.method == "POST":
        action = request.form.get("action")
        now = datetime.now().isoformat(timespec="seconds")
        if action == "comment":
            body = request.form.get("body", "").strip()
            if body:
                db.execute(
                    "INSERT INTO comments (work_order_id, user_id, body,"
                    " created_at) VALUES (?, ?, ?, ?)",
                    (order_id, user["id"], body, now),
                )
                audit(db, user["id"], "comment", f"work order #{order_id}")
        elif action == "update":
            if user["role"] not in ("admin", "technician"):
                flash("Only admins and technicians can update work orders.",
                      "warning")
                return redirect(url_for("work_order_detail", order_id=order_id))
            status = request.form.get("status", order["status"])
            if status not in STATUSES:
                status = order["status"]
            completed_at = now if status == "Complete" else order["completed_at"]
            db.execute(
                "UPDATE work_orders SET status = ?, priority = ?,"
                " assignee_id = ?, due_date = ?, updated_at = ?,"
                " completed_at = ? WHERE id = ?",
                (status, request.form.get("priority", order["priority"]),
                 request.form.get("assignee_id") or None,
                 request.form.get("due_date") or None, now,
                 completed_at, order_id),
            )
            audit(db, user["id"], "update_work_order",
                  f"#{order_id} status -> {status}")
            flash("Work order updated.", "success")
        db.commit()
        return redirect(url_for("work_order_detail", order_id=order_id))

    comments = db.execute(
        "SELECT c.*, u.display_name FROM comments c"
        " JOIN users u ON u.id = c.user_id"
        " WHERE c.work_order_id = ? ORDER BY c.created_at",
        (order_id,),
    ).fetchall()
    technicians = db.execute(
        "SELECT id, display_name FROM users"
        " WHERE role IN ('technician', 'admin') ORDER BY display_name"
    ).fetchall()
    return render_template(
        "work_order_detail.html", order=order, comments=comments,
        technicians=technicians, statuses=STATUSES, priorities=PRIORITIES)

if __name__ == "__main__":
    init_db()
    app.run(debug=True)