"""Create the two public test accounts of the README, and log in with both.

    python scripts/test_accounts.py https://YOUR-HOST

Running it again is safe: an account that exists is only logged in. The passwords are public on purpose.
"""

import sys

import httpx

ACCOUNTS = (
    {"email": "veg.tester@example.com", "password": "twiggy-veg-2026", "name": "Veg Tester",
     "city": "Bengaluru", "diet": "veg", "allergens": ["peanut"]},
    {"email": "nonveg.tester@example.com", "password": "twiggy-nonveg-2026", "name": "Nonveg Tester",
     "city": "Mumbai", "diet": "nonveg", "allergens": []},
)


def main(base_url: str) -> int:
    failed = 0
    for account in ACCOUNTS:
        signup = httpx.post(f"{base_url}/api/auth/signup", json=account, timeout=30)
        login = {key: account[key] for key in ("email", "password")}
        response = httpx.post(f"{base_url}/api/auth/login", json=login, timeout=30)
        profile = response.json().get("profile", {})
        works = response.status_code == 200 and all(profile[key] == account[key] for key in ("city", "diet", "allergens"))
        failed += not works
        created = "created" if signup.is_success else "already there" if works else f"not created, HTTP {signup.status_code}"
        print(f"{'PASS' if works else 'FAIL'}  {account['email']}: {created}, login HTTP {response.status_code}")
    return failed


if __name__ == "__main__":
    sys.exit(main(sys.argv[1].rstrip("/")) if len(sys.argv) == 2 else __doc__)
