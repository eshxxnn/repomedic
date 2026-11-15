"""Builds a polyglot sample repo used by tests (also importable)."""
import sys, textwrap
from pathlib import Path

FILES = {
    "README.md": "# demo\n",
    "setup.sh": "#!/bin/sh\nset -e\necho installing\nmkdir -p out\ncp a b\necho done\n",
    "backend/pyproject.toml": "[project]\nname='b'\n",
    "backend/app/pricing.py": '''
        def discount(total: float, pct: float) -> float:
            """Return total reduced by pct percent."""
            return total - total * pct / 100

        def checkout(total):
            return discount(total, 10)
    ''',
    "frontend/package.json": '{"name": "f"}',
    "frontend/package-lock.json": "{}",
    "frontend/src/cart.ts": '''
        import { fmt } from "./fmt";

        export class Cart {
          items: number[] = [];
          add(price: number): number {
            this.items.push(price);
            return this.total();
          }
          total(): number {
            return this.items.reduce((a, b) => a + b, 0);
          }
        }

        export function emptyHook(): void {}

        export const label = (n: number) => fmt(n);
    ''',
    "frontend/src/fmt.ts": '''
        export function fmt(n: number): string {
          return "$" + n.toFixed(2);
        }
    ''',
    "frontend/src/routes.js": '''
        const express = require("express");
        const app = express();
        app.get("/health", (req, res) => {
          res.send("ok");
        });
    ''',
    "frontend/dist/bundle.min.js": "function a(){return 1}",
    "frontend/node_modules/lib/index.js": "function x(){}",
    "services/go.mod": "module svc\n",
    "services/main.go": '''
        package main

        type Store struct{ n int }

        func (s *Store) Inc() int {
            s.n++
            return s.n
        }

        func main() {
            s := &Store{}
            s.Inc()
            helper()
        }

        func helper() {}
    ''',
    "native/src/lib.rs": '''
        pub struct Acc { v: i64 }
        impl Acc {
            pub fn add(&mut self, x: i64) -> i64 { self.v += x; self.v }
        }
        pub fn twice(x: i64) -> i64 { x * 2 }
    ''',
    "native/Cargo.toml": "[package]\nname='n'\n",
    "java/src/Account.java": '''
        public abstract class Account {
            private int balance;
            public Account(int b) { this.balance = b; }
            public int withdraw(int amt) { balance -= amt; return balance; }
            public abstract void audit();
        }
    ''',
    "legacy/util.c": '''
        #include <stdio.h>
        static int clamp(int v, int lo, int hi) { return v < lo ? lo : (v > hi ? hi : v); }
        int scale(int v) { return clamp(v * 2, 0, 100); }
    ''',
    "db/migrations/001_init.sql": "CREATE TABLE users (id int primary key, email text);\nCREATE INDEX idx ON users(email);\nINSERT INTO users VALUES (1, 'a');\nUPDATE users SET email = 'b' WHERE id = 1;\nDELETE FROM users WHERE id = 2;\n",
    "mobile/lib/main.dart": "int add(int a, int b) {\n  return a + b;\n}\nint sub(int a, int b) {\n  return a - b;\n}\nvoid main() {\n  print(add(1, 2));\n}\n",
    "assets/logo.png": b"\x89PNG\r\n\x1a\n\x00\x00\x00binary",
    "config/settings.yaml": "debug: true\n",
    "notes.weird": "just some text\n",
}


def build(root: Path) -> Path:
    for rel, body in FILES.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(body, bytes):
            p.write_bytes(body)
        else:
            p.write_text(textwrap.dedent(body).lstrip("\n"), encoding="utf-8")
    return root


if __name__ == "__main__":
    build(Path(sys.argv[1]))
