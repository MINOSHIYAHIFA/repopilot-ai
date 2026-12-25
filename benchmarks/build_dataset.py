"""Build the curated RepoPilot benchmark dataset.

Run from the repository root:
    python benchmarks/build_dataset.py

The benchmark combines injected defects in three small Python mini-projects
with hand-labelled feature pull requests whose defects are realistic semantic
or security bugs. Every expected finding is anchored to an added line.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from repopilot.diff_parser import build_unified_diff, parse_unified_diff  # noqa: E402
from repopilot.models import PullRequestDiff  # noqa: E402

# ---------------------------------------------------------------------------
# Base mini-projects
# ---------------------------------------------------------------------------

TASKLITE: dict[str, str] = {
    "tasklite/__init__.py": '"""Tasklite: a tiny task manager used as a benchmark project."""\n',
    "tasklite/models.py": '''"""Domain models for Tasklite."""

from dataclasses import asdict, dataclass, field


@dataclass
class Task:
    id: int
    title: str
    priority: int = 2
    done: bool = False
    tags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        """Return a JSON-serialisable representation."""
        return asdict(self)
''',
    "tasklite/storage.py": '''"""Persistent task storage for Tasklite."""

import json
from pathlib import Path

from .models import Task


class TaskStore:
    """JSON-file backed task store."""

    def __init__(self, path):
        self.path = Path(path)
        self.tasks = self._load()

    def _load(self):
        if not self.path.exists():
            return []
        with self.path.open("r", encoding="utf-8") as fh:
            return [Task(**item) for item in json.load(fh)]

    def _save(self):
        with self.path.open("w", encoding="utf-8") as fh:
            json.dump([task.to_dict() for task in self.tasks], fh, indent=2)

    def add_task(self, title, priority=2, tags=None):
        """Add a task and persist the store."""
        task = Task(
            id=len(self.tasks) + 1,
            title=title,
            priority=priority,
            tags=list(tags or []),
        )
        self.tasks.append(task)
        self._save()
        return task

    def get_task(self, task_id):
        """Return a task by id, or None."""
        return next((task for task in self.tasks if task.id == task_id), None)

    def complete_task(self, task_id):
        """Mark a task complete and report whether it existed."""
        task = self.get_task(task_id)
        if task is None:
            return False
        task.done = True
        self._save()
        return True

    def delete_task(self, task_id):
        """Delete a task and report whether anything changed."""
        remaining = [task for task in self.tasks if task.id != task_id]
        changed = len(remaining) != len(self.tasks)
        self.tasks = remaining
        if changed:
            self._save()
        return changed

    def list_tasks(self, include_done=True):
        """Return tasks, optionally excluding completed ones."""
        if include_done:
            return list(self.tasks)
        return [task for task in self.tasks if not task.done]
''',
    "tasklite/services.py": '''"""Application services for Tasklite."""

from .models import Task
from .storage import TaskStore


def create_task(store: TaskStore, title: str, priority: int = 2, tags=None) -> Task:
    """Create and persist a task."""
    cleaned = title.strip()
    if not cleaned:
        raise ValueError("title must not be empty")
    if priority not in (1, 2, 3):
        raise ValueError("priority must be 1, 2 or 3")
    return store.add_task(cleaned, priority=priority, tags=tags)


def complete_task(store: TaskStore, task_id: int) -> bool:
    """Mark a task as complete."""
    return store.complete_task(task_id)


def summarize(store: TaskStore) -> dict:
    """Return aggregate task counts."""
    tasks = store.list_tasks()
    done = len([task for task in tasks if task.done])
    return {"total": len(tasks), "done": done, "open": len(tasks) - done}
''',
    "tasklite/reporting.py": '''"""Formatting helpers for Tasklite output."""

from .models import Task


def format_task(task: Task) -> str:
    """Render one task as a single line."""
    marker = "x" if task.done else " "
    return f"[{marker}] #{task.id} (p{task.priority}) {task.title}"


def build_summary(tasks: list[Task]) -> str:
    """Render a compact summary of task counts."""
    done = len([task for task in tasks if task.done])
    return f"{len(tasks)} tasks, {done} done, {len(tasks) - done} open"
''',
    "tasklite/cli.py": '''"""Command-line helpers for Tasklite."""

from .reporting import build_summary, format_task

USAGE = "usage: tasklite add <title> | list | done <id>"


def parse_priority(raw):
    """Parse a priority flag, defaulting to 2."""
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 2
    return value if value in (1, 2, 3) else 2


def render_list(store, include_done=True):
    """Render the task list."""
    tasks = store.list_tasks(include_done=include_done)
    if not tasks:
        return "No tasks yet."
    return "\\n".join(format_task(task) for task in tasks) + "\\n" + build_summary(tasks)


def main(argv=None):
    """Run the CLI and return output text."""
    args = list(argv or [])
    if not args:
        return USAGE
    if args[0] == "list":
        return USAGE
    return "unknown command: " + args[0]
''',
}

MINIBLOG: dict[str, str] = {
    "miniblog/__init__.py": '"""Miniblog: a tiny blog package used as a benchmark project."""\n',
    "miniblog/models.py": '''"""Data models for Miniblog."""

from dataclasses import asdict, dataclass, field


@dataclass
class Post:
    id: int
    title: str
    body: str
    author_id: int
    published: bool = False
    tags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        """Return a JSON-serialisable representation."""
        return asdict(self)
''',
    "miniblog/repository.py": '''"""Database access for blog posts."""

from .models import Post


class PostRepository:
    """SQL-backed repository for posts."""

    def __init__(self, connection):
        self.connection = connection

    @staticmethod
    def _row_to_post(row):
        if row is None:
            return None
        return Post(
            id=row[0],
            title=row[1],
            body=row[2],
            author_id=row[3],
            published=bool(row[4]),
        )

    def _execute(self, sql, params=()):
        cursor = self.connection.execute(sql, params)
        self.connection.commit()
        return cursor

    def get(self, post_id):
        """Return a post by id, or None."""
        row = self._execute(
            "SELECT id, title, body, author_id, published FROM posts WHERE id = ?",
            (post_id,),
        ).fetchone()
        return self._row_to_post(row)

    def list_published(self):
        """Return all published posts."""
        rows = self._execute(
            "SELECT id, title, body, author_id, published FROM posts WHERE published = 1"
        ).fetchall()
        return [self._row_to_post(row) for row in rows]

    def save(self, post):
        """Insert or update a post."""
        if post.id is None:
            cursor = self._execute(
                "INSERT INTO posts (title, body, author_id, published) VALUES (?, ?, ?, ?)",
                (post.title, post.body, post.author_id, int(post.published)),
            )
            post.id = cursor.lastrowid
        else:
            self._execute(
                "UPDATE posts SET title = ?, body = ?, published = ? WHERE id = ?",
                (post.title, post.body, int(post.published), post.id),
            )
        return post
''',
    "miniblog/auth.py": '''"""Authentication helpers for Miniblog."""

import hashlib
import hmac


def hash_password(password: str, salt: str) -> str:
    """Derive a password hash."""
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000
    ).hex()


def verify_password(password: str, salt: str, expected_hash: str) -> bool:
    """Check a password against a stored hash."""
    return hmac.compare_digest(hash_password(password, salt), expected_hash)


def is_admin(user: dict) -> bool:
    """Return whether the user has the admin role."""
    return user.get("role") == "admin"
''',
    "miniblog/render.py": '''"""HTML rendering helpers for Miniblog."""

import html


def escape_html(text: str) -> str:
    """Escape text for safe HTML interpolation."""
    return html.escape(str(text), quote=True)


def format_post_body(body: str) -> str:
    """Render paragraphs from plain text."""
    paragraphs = [part.strip() for part in body.split("\\n\\n") if part.strip()]
    return "".join(f"<p>{escape_html(part)}</p>" for part in paragraphs)


def render_post(post, *, include_meta: bool = False, include_comments: bool = False) -> str:
    """Render a post article."""
    meta = f"<footer>Post #{post.id}</footer>" if include_meta else ""
    comments = "<section class='comments'></section>" if include_comments else ""
    return (
        f"<article><h1>{escape_html(post.title)}</h1>"
        f"{format_post_body(post.body)}{meta}{comments}</article>"
    )


def render_index(posts) -> str:
    """Render a list of post links."""
    items = "".join(f"<li>{escape_html(post.title)}</li>" for post in posts)
    return f"<ul class='posts'>{items}</ul>"
''',
    "miniblog/service.py": '''"""Application services for Miniblog."""

from .auth import is_admin
from .models import Post
from .repository import PostRepository


def create_post(
    repo: PostRepository,
    title: str,
    body: str,
    author_id: int,
    published: bool = False,
) -> Post:
    """Create and persist a post."""
    if not title.strip():
        raise ValueError("title must not be empty")
    post = Post(
        id=None,
        title=title.strip(),
        body=body,
        author_id=author_id,
        published=published,
    )
    return repo.save(post)


def publish_post(repo: PostRepository, post_id: int, user: dict) -> Post:
    """Publish a post if the user is allowed to."""
    post = repo.get(post_id)
    if post is None:
        raise LookupError("post not found")
    if post.author_id != user.get("id") and not is_admin(user):
        raise PermissionError("not allowed to publish this post")
    post.published = True
    return repo.save(post)


def list_feed(repo: PostRepository) -> list[Post]:
    """Return published posts newest-first."""
    return sorted(repo.list_published(), key=lambda post: post.id, reverse=True)
''',
}

SHOPAPI: dict[str, str] = {
    "shopapi/__init__.py": '"""ShopApi: a tiny storefront package used as a benchmark project."""\n',
    "shopapi/catalog.py": '''"""Product catalog domain logic."""

from dataclasses import dataclass, field


@dataclass
class Product:
    id: int
    name: str
    price_cents: int
    stock: int = 0
    tags: list[str] = field(default_factory=list)


class Catalog:
    """In-memory product catalog."""

    def __init__(self, products=None):
        self._products = {product.id: product for product in (products or [])}

    def add(self, product: Product) -> None:
        """Add or replace a product."""
        self._products[product.id] = product

    def get_product(self, product_id: int):
        """Return a product by id, or None."""
        return self._products.get(product_id)

    def list_products(self) -> list[Product]:
        """Return every product."""
        return list(self._products.values())

    def search_products(self, query: str) -> list[Product]:
        """Return products whose name contains the query."""
        needle = query.strip().lower()
        return [product for product in self._products.values() if needle in product.name.lower()]

    def reserve_stock(self, product_id: int, quantity: int) -> bool:
        """Reserve stock if enough is available."""
        product = self.get_product(product_id)
        if product is None or quantity <= 0 or product.stock < quantity:
            return False
        product.stock -= quantity
        return True

    @staticmethod
    def apply_discount(product: Product, percent: float) -> int:
        """Return the discounted price in cents."""
        return int(round(product.price_cents * (1 - percent / 100)))
''',
    "shopapi/pricing.py": '''"""Order pricing helpers."""


def calculate_total(items, tax_rate=0.2):
    """Return the order total in cents."""
    subtotal = sum(item["price_cents"] * item["quantity"] for item in items)
    tax = int(round(subtotal * tax_rate))
    return subtotal + tax


def apply_coupon(total_cents, coupon_percent):
    """Apply a percentage coupon to a total."""
    if not 0 <= coupon_percent <= 100:
        raise ValueError("coupon percent must be between 0 and 100")
    return int(round(total_cents * (1 - coupon_percent / 100)))


def format_price(cents):
    """Format cents as a dollar string."""
    return f"${cents / 100:.2f}"
''',
    "shopapi/orders.py": '''"""Order services."""

from .catalog import Catalog
from .pricing import apply_coupon, calculate_total


class OrderService:
    """Create and refund orders."""

    def __init__(self, catalog: Catalog):
        self.catalog = catalog
        self.orders = {}
        self._next_id = 1

    def create_order(self, cart_items, customer_email):
        """Validate stock, price the cart and persist an order."""
        for item in cart_items:
            product = self.catalog.get_product(item["product_id"])
            if product is None or product.stock < item["quantity"]:
                raise ValueError("product unavailable")
        total = calculate_total(cart_items)
        order = {
            "id": self._next_id,
            "customer": customer_email,
            "items": list(cart_items),
            "total_cents": total,
            "status": "paid",
        }
        for item in cart_items:
            self.catalog.reserve_stock(item["product_id"], item["quantity"])
        self.orders[order["id"]] = order
        self._next_id += 1
        return order

    def cancel_order(self, order_id, coupon_percent=0):
        """Cancel a paid order and return the refund amount."""
        order = self.orders.get(order_id)
        if order is None or order["status"] != "paid":
            raise ValueError("order cannot be cancelled")
        refund = apply_coupon(order["total_cents"], coupon_percent)
        order["status"] = "refunded"
        return refund
''',
    "shopapi/shipping.py": '''"""Shipping cost estimates."""

FREE_SHIPPING_THRESHOLD = 5000


def estimate_shipping(weight_kg, express=False):
    """Return the shipping cost in cents."""
    base = 499 + int(weight_kg * 125)
    if express:
        return base + 900
    return base
''',
    "shopapi/api.py": '''"""Framework-agnostic API handlers used by the shop service."""

from .catalog import Catalog
from .orders import OrderService


def get_product_endpoint(catalog: Catalog, product_id: int):
    """Return a product or an error payload."""
    product = catalog.get_product(product_id)
    if product is None:
        return {"error": "not found"}, 404
    return {"id": product.id, "name": product.name, "price_cents": product.price_cents}, 200


def checkout_endpoint(order_service: OrderService, cart_items, customer_email: str):
    """Create an order or report a conflict."""
    try:
        order = order_service.create_order(cart_items, customer_email)
    except ValueError as exc:
        return {"error": str(exc)}, 409
    return {"order_id": order["id"], "total_cents": order["total_cents"]}, 201
''',
}


def _with_added(base: dict[str, str], path: str, content: str) -> dict[str, str]:
    head = dict(base)
    head[path] = content.strip("\n") + "\n"
    return head


def _with_appended(base: dict[str, str], path: str, snippet: str, *, strip_indent: bool = False) -> dict[str, str]:
    head = dict(base)
    addition = snippet.strip("\n")
    if strip_indent:
        addition = "\n".join(line[4:] if line.startswith("    ") else line for line in addition.splitlines())
    head[path] = base[path].rstrip("\n") + "\n\n" + addition + "\n"
    return head


def _find_added_line(diff: PullRequestDiff, path: str, marker: str) -> tuple[int, str]:
    matches: list[tuple[int, str]] = []
    for file_diff in diff.files:
        if file_diff.new_path != path:
            continue
        for line in file_diff.added_lines():
            if line.new_line is not None:
                if marker in line.content:
                    matches.append((line.new_line, line.content))
    if not matches:
        raise ValueError(f"Marker {marker!r} not found in added lines of {path}")
    if len(matches) > 1:
        raise ValueError(f"Marker {marker!r} matched multiple added lines in {path}: {matches}")
    return matches[0]


def _case(
    *,
    case_id: str,
    project: str,
    source: str,
    title: str,
    description: str,
    base: dict[str, str],
    head: dict[str, str],
    labels: list[dict[str, Any]],
) -> dict[str, Any]:
    diff_text = build_unified_diff(base, head)
    diff = parse_unified_diff(diff_text)
    if not diff.files:
        raise ValueError(f"Case {case_id} produced an empty diff")
    expected = []
    for index, label in enumerate(labels, start=1):
        line_number, line_content = _find_added_line(diff, label["file_path"], label["marker"])
        expected.append(
            {
                "id": f"{case_id}-e{index}",
                "file_path": label["file_path"],
                "line": line_number,
                "line_content": line_content.strip(),
                "category": label["category"],
                "severity": label["severity"],
                "title": label["title"],
                "rationale": label["rationale"],
                "source": source,
            }
        )
    return {
        "id": case_id,
        "project": project,
        "source": source,
        "title": title,
        "description": description,
        "base_files": base,
        "head_files": head,
        "diff": diff_text,
        "expected": expected,
    }


def build_dataset() -> dict[str, Any]:
    cases: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ Tasklite
    head = _with_appended(
        TASKLITE,
        "tasklite/services.py",
        '''
def complete_many(store, task_ids):
    """Mark several tasks as complete."""
    return [complete_task(store) for task_id in task_ids]
''',
    )
    cases.append(
        _case(
            case_id="inj-task-01",
            project="tasklite",
            source="injected",
            title="Add bulk completion helper",
            description="Introduces complete_many so the CLI can close several tasks at once.",
            base=TASKLITE,
            head=head,
            labels=[
                {
                    "file_path": "tasklite/services.py",
                    "marker": "complete_task(store) for task_id in task_ids",
                    "category": "bug",
                    "severity": "high",
                    "title": "complete_task is called without the required task_id",
                    "rationale": "complete_task(store, task_id) needs two arguments; calling it with only the store raises TypeError for every id.",
                }
            ],
        )
    )

    head = _with_added(
        TASKLITE,
        "tasklite/sync.py",
        '''
"""Synchronise tasks with a remote service."""

import requests

API_TOKEN = "tl_live_7c1d9e4a2b6f8035d1aa"


def push_tasks(payload):
    """Send a task snapshot to the sync service."""
    response = requests.post(
        "https://sync.example.test/tasks",
        json=payload,
        headers={"Authorization": f"Bearer {API_TOKEN}"},
        timeout=10,
    )
    response.raise_for_status()
    return response.json()
''',
    )
    cases.append(
        _case(
            case_id="inj-task-02",
            project="tasklite",
            source="injected",
            title="Add remote sync client",
            description="Adds a small HTTP client that uploads a task snapshot to a sync service.",
            base=TASKLITE,
            head=head,
            labels=[
                {
                    "file_path": "tasklite/sync.py",
                    "marker": 'API_TOKEN = "tl_live_',
                    "category": "security",
                    "severity": "high",
                    "title": "Hardcoded API bearer token in source control",
                    "rationale": "The live-looking bearer token is committed to the repository and embedded in the Authorization header.",
                }
            ],
        )
    )

    head = _with_appended(
        TASKLITE,
        "tasklite/cli.py",
        '''
def prompt_for_title():
    """Ask the user for a task title."""
    return raw_input("Task title: ").strip()
''',
    )
    cases.append(
        _case(
            case_id="inj-task-03",
            project="tasklite",
            source="injected",
            title="Add interactive title prompt",
            description="Adds a helper that prompts for a task title before creating a task.",
            base=TASKLITE,
            head=head,
            labels=[
                {
                    "file_path": "tasklite/cli.py",
                    "marker": 'raw_input("Task title: ")',
                    "category": "bug",
                    "severity": "high",
                    "title": "Python 2 raw_input is undefined in Python 3",
                    "rationale": "raw_input was renamed to input in Python 3; the helper raises NameError as soon as it is called.",
                }
            ],
        )
    )

    # ------------------------------------------------------------------ Miniblog
    head = _with_appended(
        MINIBLOG,
        "miniblog/repository.py",
        '''
    def search_posts(self, query):
        """Search published posts by title."""
        sql = f"SELECT id, title, body, author_id, published FROM posts WHERE title LIKE '%{query}%'"
        rows = self._execute(sql).fetchall()
        return [self._row_to_post(row) for row in rows if row is not None]
''',
    )
    cases.append(
        _case(
            case_id="inj-blog-01",
            project="miniblog",
            source="injected",
            title="Add keyword search to the post repository",
            description="Adds PostRepository.search_posts for the upcoming search page.",
            base=MINIBLOG,
            head=head,
            labels=[
                {
                    "file_path": "miniblog/repository.py",
                    "marker": "sql = f\"SELECT id, title",
                    "category": "security",
                    "severity": "high",
                    "title": "SQL injection through an f-string query",
                    "rationale": "The query parameter is interpolated directly into SQL, so quotes or UNION clauses in the search term change the query.",
                }
            ],
        )
    )

    head = _with_added(
        MINIBLOG,
        "miniblog/imports.py",
        '''
"""Draft import helpers."""

import pickle


def load_draft(blob):
    """Restore a draft from serialized data."""
    return pickle.loads(blob)


def load_tags(blob):
    """Restore a tag list from JSON."""
    import json

    return json.loads(blob.decode("utf-8"))
''',
    )
    cases.append(
        _case(
            case_id="inj-blog-02",
            project="miniblog",
            source="injected",
            title="Add draft import utility",
            description="Adds helpers to restore drafts and their tags from uploaded backup data.",
            base=MINIBLOG,
            head=head,
            labels=[
                {
                    "file_path": "miniblog/imports.py",
                    "marker": "return pickle.loads(blob)",
                    "category": "security",
                    "severity": "high",
                    "title": "Untrusted pickle data can execute code during deserialization",
                    "rationale": "load_draft feeds uploaded bytes directly to pickle.loads, which can construct arbitrary objects and execute code.",
                }
            ],
        )
    )

    head = _with_added(
        MINIBLOG,
        "miniblog/collections.py",
        '''
"""Helpers for grouping posts into named collections."""


def add_to_collection(post_id, collection=[]):
    """Append a post id to a collection and return it."""
    collection.append(post_id)
    return collection


def collection_size(collection):
    """Return the number of posts in a collection."""
    return len(collection)
''',
    )
    cases.append(
        _case(
            case_id="inj-blog-03",
            project="miniblog",
            source="injected",
            title="Add post collection helpers",
            description="Adds utilities for building per-request post collections.",
            base=MINIBLOG,
            head=head,
            labels=[
                {
                    "file_path": "miniblog/collections.py",
                    "marker": "def add_to_collection(post_id, collection=[])",
                    "category": "bug",
                    "severity": "medium",
                    "title": "Mutable default list leaks posts between calls",
                    "rationale": "The default list is shared by every call that omits collection, so different collections accumulate each other's post ids.",
                }
            ],
        )
    )

    head = _with_added(
        MINIBLOG,
        "miniblog/cards.py",
        '''
"""Compact post cards for the dashboard."""

from .render import render_post


def render_card(post, show_meta, show_comments):
    """Render a post card with optional metadata and comments."""
    html = render_post(post, show_meta, show_comments)
    return f"<article class='card'>{html}</article>"
''',
    )
    cases.append(
        _case(
            case_id="inj-blog-04",
            project="miniblog",
            source="injected",
            title="Add compact post card renderer",
            description="Adds render_card for the dashboard grid, reusing the full post renderer.",
            base=MINIBLOG,
            head=head,
            labels=[
                {
                    "file_path": "miniblog/cards.py",
                    "marker": "render_post(post, show_meta, show_comments)",
                    "category": "bug",
                    "severity": "high",
                    "title": "render_post options must be passed as keyword arguments",
                    "rationale": "render_post only accepts one positional argument; include_meta and include_comments are keyword-only, so render_card raises TypeError.",
                }
            ],
        )
    )

    # ------------------------------------------------------------------ ShopApi
    head = _with_added(
        SHOPAPI,
        "shopapi/checkout.py",
        '''
"""Checkout helpers."""

from .pricing import calculate_total


def quote_total(cart_items):
    """Return the estimated order total in cents."""
    total = calculate_total(cart_items, tax=0.1)
    return int(total)
''',
    )
    cases.append(
        _case(
            case_id="inj-shop-01",
            project="shopapi",
            source="injected",
            title="Add checkout quote helper",
            description="Adds a helper that prices a cart with a reduced tax rate for a promotional market.",
            base=SHOPAPI,
            head=head,
            labels=[
                {
                    "file_path": "shopapi/checkout.py",
                    "marker": "calculate_total(cart_items, tax=0.1)",
                    "category": "bug",
                    "severity": "high",
                    "title": "calculate_total has no tax keyword argument",
                    "rationale": "pricing.calculate_total(items, tax_rate=0.2) expects tax_rate; passing tax= raises TypeError on every quote.",
                }
            ],
        )
    )

    head = _with_added(
        SHOPAPI,
        "shopapi/backup.py",
        '''
"""Database backup helpers."""

import subprocess


def backup_database(destination):
    """Dump the database into a gzip archive."""
    command = f"pg_dump shopapi | gzip > {destination}"
    subprocess.run(command, shell=True, check=True)
    return destination
''',
    )
    cases.append(
        _case(
            case_id="inj-shop-02",
            project="shopapi",
            source="injected",
            title="Add database backup task",
            description="Adds a maintenance helper that writes a compressed database dump to a chosen path.",
            base=SHOPAPI,
            head=head,
            labels=[
                {
                    "file_path": "shopapi/backup.py",
                    "marker": "subprocess.run(command, shell=True, check=True)",
                    "category": "security",
                    "severity": "high",
                    "title": "Shell injection risk from shell=True with an interpolated path",
                    "rationale": "destination is interpolated into a shell command that runs with shell=True; metacharacters can run arbitrary commands.",
                }
            ],
        )
    )

    head = _with_added(
        SHOPAPI,
        "shopapi/rates.py",
        '''
"""Remote shipping rate lookup."""

import requests

RATES_URL = "https://rates.example.test/v1/quote"


def fetch_rate(postal_code):
    """Fetch a shipping quote for a postal code."""
    response = requests.get(f"{RATES_URL}?postal_code={postal_code}")
    if response.status_code != 200:
        raise RuntimeError("rate service failed")
    return response.json()
''',
    )
    cases.append(
        _case(
            case_id="inj-shop-03",
            project="shopapi",
            source="injected",
            title="Add shipping rate lookup",
            description="Adds a synchronous client for the external shipping-rate service.",
            base=SHOPAPI,
            head=head,
            labels=[
                {
                    "file_path": "shopapi/rates.py",
                    "marker": "response = requests.get(",
                    "category": "bug",
                    "severity": "medium",
                    "title": "HTTP request has no timeout",
                    "rationale": "requests.get blocks indefinitely when the rate service stalls, tying up the checkout worker.",
                }
            ],
        )
    )

    head = _with_added(
        SHOPAPI,
        "shopapi/notes.py",
        '''
"""Customer note helpers."""


def format_note(order):
    """Return a one-line customer note."""
    message = f"{customer_name} left a note: {order.get('note', '')}"
    return message.strip()
''',
    )
    cases.append(
        _case(
            case_id="inj-shop-04",
            project="shopapi",
            source="injected",
            title="Add customer note formatter",
            description="Adds a small formatter for customer order notes shown on the packing slip.",
            base=SHOPAPI,
            head=head,
            labels=[
                {
                    "file_path": "shopapi/notes.py",
                    "marker": "message = f\"{customer_name} left a note",
                    "category": "bug",
                    "severity": "high",
                    "title": "customer_name is never defined",
                    "rationale": "The formatter references customer_name instead of reading the customer from order, so every call raises NameError.",
                }
            ],
        )
    )

    # ---------------------------------------------------------- Hand-labelled PRs
    head = _with_added(
        MINIBLOG,
        "miniblog/pagination.py",
        '''
"""Pagination helpers for post listings."""


def paginate_posts(posts, page, per_page=10):
    """Return the posts for a 1-based page number."""
    start = page * per_page
    end = start + per_page
    return posts[start:end]


def page_count(total_posts, per_page=10):
    """Return the total number of pages."""
    return (total_posts + per_page - 1) // per_page
''',
    )
    cases.append(
        _case(
            case_id="real-blog-01",
            project="miniblog",
            source="hand_labelled",
            title="Add pagination helper for post listings",
            description="Feature pull request: paginate_posts takes a 1-based page number for the archive page.",
            base=MINIBLOG,
            head=head,
            labels=[
                {
                    "file_path": "miniblog/pagination.py",
                    "marker": "start = page * per_page",
                    "category": "bug",
                    "severity": "medium",
                    "title": "Off-by-one pagination skips the first page",
                    "rationale": "page is documented and used as 1-based, but start = page * per_page starts page 1 at index per_page; page_count pages then yield an empty last page.",
                }
            ],
        )
    )

    head = _with_added(
        MINIBLOG,
        "miniblog/export.py",
        '''
"""CSV export helper for the admin dashboard."""


def posts_to_csv(posts):
    """Return all posts as CSV text."""
    lines = ["id,title,published"]
    for post in posts:
        lines.append(f"{post.id},{post.title},{post.published}")
    return "\\n".join(lines)
''',
    )
    cases.append(
        _case(
            case_id="real-blog-02",
            project="miniblog",
            source="hand_labelled",
            title="Add CSV export for posts",
            description="Feature pull request: the admin dashboard can now download a CSV of all posts.",
            base=MINIBLOG,
            head=head,
            labels=[
                {
                    "file_path": "miniblog/export.py",
                    "marker": 'lines.append(f"{post.id},{post.title},{post.published}")',
                    "category": "bug",
                    "severity": "medium",
                    "title": "CSV rows are assembled without escaping",
                    "rationale": "A title containing a comma, quote or newline breaks the column layout; the csv module should be used to quote fields.",
                }
            ],
        )
    )

    head = _with_added(
        MINIBLOG,
        "miniblog/excerpt.py",
        '''
"""Excerpt rendering for post previews."""


def strip_scripts(markup):
    """Remove script tags from a post excerpt."""
    return markup.replace("<script>", "").replace("</script>", "")


def render_excerpt(markup):
    """Render an excerpt inside a container."""
    return f"<div class='excerpt'>{strip_scripts(markup)}</div>"
''',
    )
    cases.append(
        _case(
            case_id="real-blog-03",
            project="miniblog",
            source="hand_labelled",
            title="Add rich excerpt sanitizer",
            description="Feature pull request: renders post excerpts with a lightweight script-tag filter.",
            base=MINIBLOG,
            head=head,
            labels=[
                {
                    "file_path": "miniblog/excerpt.py",
                    "marker": 'return markup.replace("<script>", "").replace("</script>", "")',
                    "category": "security",
                    "severity": "high",
                    "title": "Blocklist sanitizer can be bypassed",
                    "rationale": "Only exact lowercase literal script tags are removed; mixed case, attributes, and event-handler attributes such as <img onerror=...> pass through and enable stored XSS.",
                }
            ],
        )
    )

    head = _with_added(
        TASKLITE,
        "tasklite/filters.py",
        '''
"""Filtering helpers for task lists."""


def filter_tasks(tasks, tag=None, min_priority=None):
    """Return tasks that match every supplied filter."""
    result = []
    for task in tasks:
        if tag is not None and tag in task.tags:
            result.append(task)
        elif min_priority is not None and task.priority >= min_priority:
            result.append(task)
    return result
''',
    )
    cases.append(
        _case(
            case_id="real-task-01",
            project="tasklite",
            source="hand_labelled",
            title="Add tag and priority filter",
            description="Feature pull request: filter a task list by tag and/or minimum priority.",
            base=TASKLITE,
            head=head,
            labels=[
                {
                    "file_path": "tasklite/filters.py",
                    "marker": "elif min_priority is not None and task.priority >= min_priority:",
                    "category": "bug",
                    "severity": "medium",
                    "title": "Filters are combined with OR and no-filter calls return nothing",
                    "rationale": "The elif makes filter_tasks return the union of tag and priority matches instead of requiring both, and returns an empty list when neither filter is supplied.",
                }
            ],
        )
    )

    head = _with_added(
        SHOPAPI,
        "shopapi/messages.py",
        '''
"""Customer-facing cart messages."""

from .shipping import FREE_SHIPPING_THRESHOLD, estimate_shipping


def shipping_message(cart_total_cents, weight_kg):
    """Return a message describing the shipping cost."""
    shipping = estimate_shipping(weight_kg)
    if cart_total_cents / 100 >= FREE_SHIPPING_THRESHOLD:
        return f"Free shipping applied. Standard rate: {shipping} cents."
    remaining = FREE_SHIPPING_THRESHOLD - cart_total_cents
    return f"Add {remaining} cents for free shipping. Otherwise shipping is {shipping} cents."
''',
    )
    cases.append(
        _case(
            case_id="real-shop-01",
            project="shopapi",
            source="hand_labelled",
            title="Add free-shipping progress message",
            description="Feature pull request: adds the cart banner that tells customers how far they are from free shipping.",
            base=SHOPAPI,
            head=head,
            labels=[
                {
                    "file_path": "shopapi/messages.py",
                    "marker": "if cart_total_cents / 100 >= FREE_SHIPPING_THRESHOLD:",
                    "category": "bug",
                    "severity": "medium",
                    "title": "Dollars are compared with a cents threshold",
                    "rationale": "FREE_SHIPPING_THRESHOLD is 5000 cents, while cart_total_cents / 100 is dollars; free shipping only triggers at $5,000 and the remaining-cents message is wrong.",
                }
            ],
        )
    )

    return {
        "schema_version": 1,
        "name": "repopilot-curated-benchmark-v1",
        "description": (
            "Curated pull-request benchmark combining injected defects in three bundled Python "
            "mini-projects with hand-labelled feature PRs that contain realistic semantic or "
            "security bugs. All expected findings are anchored to added lines."
        ),
        "matching": {
            "require_same_file": True,
            "require_same_category": True,
            "line_tolerance": 1,
        },
        "cases": cases,
    }


def main() -> None:
    dataset = build_dataset()
    output = Path(__file__).resolve().parent / "dataset.json"
    output.write_text(json.dumps(dataset, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    cases = dataset["cases"]
    labels = sum(len(case["expected"]) for case in cases)
    injected = sum(1 for case in cases if case["source"] == "injected")
    print(f"Wrote {output} ({len(cases)} cases, {injected} injected, {labels} expected findings)")


if __name__ == "__main__":
    main()
