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