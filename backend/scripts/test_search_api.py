
import requests
import getpass
import json
import time

BASE_URL = "http://127.0.0.1:8000"

session = requests.Session()
session.headers.update({"Content-Type": "application/json"})

print("=" * 65)
print("COPILOT AUTHENTICATED SEARCH API TEST")
print("=" * 65)

# STEP 1: Login
username = input("Username: ").strip()
password = getpass.getpass("Password: ")

try:
    start = time.perf_counter()

    response = session.post(
        f"{BASE_URL}/api/auth/login",
        json={
            "username": username,
            "password": password
        },
        timeout=30
    )

    print("\n[LOGIN] HTTP:", response.status_code)
    print("[LOGIN] Duration:", round(time.perf_counter() - start, 2), "seconds")

    if response.status_code != 200:
        print("[FAIL] Login unsuccessful.")
        print(response.text[:2000])
        raise SystemExit(1)

    login_data = response.json()
    token = login_data.get("access_token")

    if not token:
        print("[FAIL] Login response did not contain access_token.")
        raise SystemExit(1)

    session.headers.update({
        "Authorization": f"Bearer {token}"
    })

    print("[PASS] Login successful.")
    print("[INFO] Authenticated user:", login_data.get("user", {}).get("username"))
    print("[INFO] Role:", login_data.get("user", {}).get("role"))

except requests.RequestException as exc:
    print("[FAIL] Login request:", repr(exc))
    raise SystemExit(1)


# STEP 2: Verify authenticated identity
try:
    response = session.get(
        f"{BASE_URL}/api/auth/me",
        timeout=30
    )

    print("\n[AUTH ME] HTTP:", response.status_code)

    if response.status_code != 200:
        print("[FAIL] Token verification failed:", response.text[:2000])
        raise SystemExit(1)

    print("[PASS] Token accepted.")
    print(json.dumps(response.json(), indent=2))

except requests.RequestException as exc:
    print("[FAIL] Identity request:", repr(exc))
    raise SystemExit(1)


# STEP 3: Check search index readiness
try:
    response = session.get(
        f"{BASE_URL}/api/health/search-index",
        timeout=30
    )

    print("\n[INDEX HEALTH] HTTP:", response.status_code)

    if response.status_code == 200:
        index_status = response.json()
        print(json.dumps(index_status, indent=2))

        if not index_status.get("ready"):
            print("[WARN] Search index is not ready yet.")
    else:
        print("[WARN] Could not retrieve index status:", response.text[:1000])

except requests.RequestException as exc:
    print("[WARN] Index health request:", repr(exc))


# STEP 4: Perform authenticated search
query = "invoice approval process"

payload = {
    "query": query,
    "top_k": 5
}

print("\n[SEARCH] Query:", query)

try:
    start = time.perf_counter()

    response = session.post(
        f"{BASE_URL}/api/search",
        json=payload,
        timeout=180
    )

    elapsed = time.perf_counter() - start

    print("\n[SEARCH] HTTP:", response.status_code)
    print("[SEARCH] Duration:", round(elapsed, 2), "seconds")

    try:
        data = response.json()
    except ValueError:
        data = {"raw_response": response.text[:5000]}

    if response.status_code == 200:
        print("[PASS] Authenticated search successful.")

        print("\nSEARCH RESULTS:")
        print(json.dumps(data, indent=2, default=str)[:15000])

        print("\n[RESULT] Total:", data.get("total"))
        print("[RESULT] Returned:", len(data.get("results", [])))

    elif response.status_code == 503:
        print("[WARN] Search index is still warming up.")
        print(json.dumps(data, indent=2))

    else:
        print("[FAIL] Search API returned an error.")
        print(json.dumps(data, indent=2))

except requests.exceptions.Timeout:
    print("[FAIL] Search request timed out.")

except requests.exceptions.ConnectionError:
    print("[FAIL] Backend is not reachable.")

except Exception as exc:
    print("[FAIL]", repr(exc))


print("\n" + "=" * 65)
print("AUTHENTICATED API TEST COMPLETED")
print("=" * 65)
