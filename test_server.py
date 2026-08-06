#!/usr/bin/env python3
"""
End-to-End Automated Test for KiCad 10 InvenTree HTTP Library Bridge
Mocks a remote InvenTree server and runs full verification of all endpoints.
"""

import os
import sys
import json
import time
import threading
import logging
import unittest
import http.server
import urllib.parse
import requests

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

MOCK_INVENTREE_PORT = 8091
MOCK_KICAD_PORT = 8092
MOCK_TOKEN = "test_inventree_token_abc"
KICAD_TOKEN = "test_kicad_token_xyz"


class MockInvenTreeRequestHandler(http.server.BaseHTTPRequestHandler):
    """Mocks standard InvenTree REST API endpoints."""

    def log_message(self, format, *args):
        # Silence default output for cleaner test run
        pass

    def check_auth(self):
        auth = self.headers.get("Authorization") or self.headers.get("AUTHORIZATION")
        if auth != f"Token {MOCK_TOKEN}":
            self.send_response(401)
            self.end_headers()
            self.wfile.write(b'{"error": "Invalid token"}')
            return False
        return True

    def do_GET(self):
        if not self.check_auth():
            return

        parsed_url = urllib.parse.urlparse(self.path)
        path = parsed_url.path.rstrip('/')
        query_params = urllib.parse.parse_qs(parsed_url.query)

        # 1. Categories Endpoint
        if path == "/api/part/category":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            categories = [
                {"pk": 1, "name": "Electronics", "parent": None},
                {"pk": 2, "name": "Resistors", "parent": 1},
                {"pk": 3, "name": "SMD", "parent": 2, "pathstring": "Electronics/Resistors/SMD"},
                {"pk": 4, "name": "Capacitors", "parent": 1}
            ]
            self.wfile.write(json.dumps(categories).encode('utf-8'))

        # 2. Parts Endpoint
        elif path == "/api/part":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            category_id = query_params.get("category", [None])[0]
            if category_id == "2":  # Resistors
                parts = [
                    {"pk": 101, "name": "10k 0603 1%", "IPN": "RES-10K-0603", "description": "10k Ohm Chip Resistor"},
                    {"pk": 102, "name": "1k 0805 5%", "IPN": "", "description": "1k Ohm Resistor"}  # Empty IPN
                ]
                self.wfile.write(json.dumps(parts).encode('utf-8'))
            else:
                self.wfile.write(json.dumps([]).encode('utf-8'))

        # 2b. Changelog Plugin Endpoint
        elif path == "/plugin/partchangelog/logs":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            
            concise = query_params.get("concise", [None])[0]
            if concise == "true":
                response_data = {
                    "concise": True,
                    "summary": {
                        "updated": {
                            "parts": [101],
                            "categories": [],
                            "parameters": []
                        },
                        "deleted": {
                            "parts": [999],
                            "categories": [],
                            "parameters": []
                        }
                    }
                }
            else:
                response_data = {
                    "logs": [
                        {
                            "id": 1,
                            "item_type": "part",
                            "item_id": 101,
                            "action": "created",
                            "timestamp": "2024-05-14T08:15:00+00:00"
                        },
                        {
                            "id": 2,
                            "item_type": "part",
                            "item_id": 999,
                            "action": "deleted",
                            "timestamp": "2024-05-14T08:16:00+00:00"
                        }
                    ]
                }
            self.wfile.write(json.dumps(response_data).encode('utf-8'))

        # 3. Part Detail Endpoint
        elif path.startswith("/api/part/") and not path.endswith("parameter"):
            part_id = path.split('/')[-1]
            if part_id == "101":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                part_detail = {
                    "pk": 101,
                    "name": "10k 0603 1%",
                    "IPN": "RES-10K-0603",
                    "description": "10k Ohm Chip Resistor",
                    "link": "https://example.com/resistor.pdf"
                }
                self.wfile.write(json.dumps(part_detail).encode('utf-8'))
            elif part_id == "102":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                part_detail = {
                    "pk": 102,
                    "name": "1k 0805 5%",
                    "IPN": "",
                    "description": "1k Ohm Resistor",
                    "link": ""
                }
                self.wfile.write(json.dumps(part_detail).encode('utf-8'))
            else:
                self.send_response(404)
                self.end_headers()

        # 4. Part Parameters Endpoint
        elif path == "/api/part/parameter":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            part_id = query_params.get("part", [None])[0]
            if part_id == "101":
                parameters = [
                    {
                        "pk": 201,
                        "part": 101,
                        "data": "10k",
                        "template_detail": {"pk": 51, "name": "Value", "units": ""}
                    },
                    {
                        "pk": 202,
                        "part": 101,
                        "data": "0.1",
                        "template_detail": {"pk": 52, "name": "Power Rating", "units": "W"}
                    },
                    {
                        "pk": 203,
                        "part": 101,
                        "data": "Device:R",
                        "template_detail": {"pk": 53, "name": "KiCad_Symbol", "units": ""}
                    },
                    {
                        "pk": 204,
                        "part": 101,
                        "data": "Resistor_SMD:R_0603_1608Metric",
                        "template_detail": {"pk": 54, "name": "KiCad_Footprint", "units": ""}
                    },
                    {
                        "pk": 205,
                        "part": 101,
                        "data": "Yageo",
                        "template_detail": {"pk": 55, "name": "Manufacturer", "units": ""}
                    },
                    {
                        "pk": 206,
                        "part": 101,
                        "data": "R",
                        "template_detail": {"pk": 56, "name": "Reference", "units": ""}
                    },
                    {
                        "pk": 207,
                        "part": 101,
                        "data": "",
                        "template_detail": {"pk": 57, "name": "Voltage Rating", "units": "V"}
                    }
                ]
                self.wfile.write(json.dumps(parameters).encode('utf-8'))
            else:
                self.wfile.write(json.dumps([]).encode('utf-8'))
        else:
            self.send_response(404)
            self.end_headers()


class TestBridgeServer(unittest.TestCase):
    """End-to-end integration tests."""

    @classmethod
    def setUpClass(cls):
        # 1. Write a temporary test_config.json pointing to the mock server
        cls.config_data = {
            "inventree": {
                "url": f"http://127.0.0.1:{MOCK_INVENTREE_PORT}",
                "token": MOCK_TOKEN,
                "read_timeout": 2
            },
            "kicad_server": {
                "host": "127.0.0.1",
                "port": MOCK_KICAD_PORT,
                "token": KICAD_TOKEN,
                "library_name": "Test InvenTree Library",
                "library_description": "Integration test library description",
                "cascade_parts": False
            },
            "mappings": {
                "symbol_parameter": "KiCad_Symbol",
                "footprint_parameter": "KiCad_Footprint",
                "require_symbol": False
            }
        }
        
        with open("test_config.json", "w", encoding="utf-8") as f:
            json.dump(cls.config_data, f)

        # 2. Start mock InvenTree server
        cls.mock_inventree = http.server.HTTPServer(
            ("127.0.0.1", MOCK_INVENTREE_PORT),
            MockInvenTreeRequestHandler
        )
        cls.mock_inventree_thread = threading.Thread(target=cls.mock_inventree.serve_forever)
        cls.mock_inventree_thread.daemon = True
        cls.mock_inventree_thread.start()
        logging.info("Mock InvenTree server started.")

        # 3. Import and start our KiCad HTTP server
        import kicache
        # Manually point to and load the test config we just wrote
        kicache.CONFIG_PATH = os.path.join(kicache.SCRIPT_DIR, "test_config.json")
        kicache.load_configuration()

        cls.kicad_server = http.server.HTTPServer(
            ("127.0.0.1", MOCK_KICAD_PORT),
            kicache.KiCadHTTPRequestHandler
        )
        cls.kicad_server_thread = threading.Thread(target=cls.kicad_server.serve_forever)
        cls.kicad_server_thread.daemon = True
        cls.kicad_server_thread.start()
        logging.info("KiCad bridge server started.")

        # Allow servers a brief moment to boot
        time.sleep(0.5)

    @classmethod
    def tearDownClass(cls):
        # Shut down servers
        cls.mock_inventree.shutdown()
        cls.kicad_server.shutdown()
        logging.info("Servers successfully shut down.")

        # Clean up test configuration
        if os.path.exists("test_config.json"):
            try:
                os.remove("test_config.json")
            except Exception as e:
                logging.warning(f"Could not clean up test config file: {e}")
        logging.info("Configuration cleaned up.")

    def setUp(self):
        self.headers = {"Authorization": f"Token {KICAD_TOKEN}"}
        self.base_url = f"http://127.0.0.1:{MOCK_KICAD_PORT}"

    def test_unauthorized(self):
        """Verify that requests with invalid or missing tokens are rejected."""
        resp = requests.get(f"{self.base_url}/v1/categories.json")
        self.assertEqual(resp.status_code, 401)
        
        resp = requests.get(f"{self.base_url}/v1/categories.json", headers={"Authorization": "Token wrong_token"})
        self.assertEqual(resp.status_code, 401)

    def test_discovery_endpoint(self):
        """Verify the discovery endpoint returns the correct relative paths."""
        resp = requests.get(f"{self.base_url}/v1", headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data.get("categories"), "/v1/categories.json")
        self.assertEqual(data.get("parts"), "/v1/parts")

        # Check path without v1 prefix
        resp = requests.get(f"{self.base_url}/", headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), data)

    def test_categories_endpoint(self):
        """Verify categories are listed and names match the full path."""
        resp = requests.get(f"{self.base_url}/v1/categories.json", headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        categories = resp.json()
        
        self.assertEqual(len(categories), 4)
        
        # Test full resolved category paths
        cat_ids_paths = {c["id"]: c["name"] for c in categories}
        self.assertEqual(cat_ids_paths["1"], "Electronics")
        # Recursive resolution fallback (parent=1)
        self.assertEqual(cat_ids_paths["2"], "Electronics/Resistors")
        # Precalculated pathstring (direct match)
        self.assertEqual(cat_ids_paths["3"], "Electronics/Resistors/SMD")
        # Alphabetical sort check
        self.assertEqual(categories[0]["name"], "Electronics")
        self.assertEqual(categories[1]["name"], "Electronics/Capacitors")

    def test_parts_by_category_endpoint(self):
        """Verify that parts are listed and named by part name (falling back to IPN)."""
        resp = requests.get(f"{self.base_url}/v1/parts/category/2.json", headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        parts = resp.json()

        self.assertEqual(len(parts), 2)

        # Part 101 has a name -> Named using the part name
        self.assertEqual(parts[0]["id"], "101")
        self.assertEqual(parts[0]["name"], "10k 0603 1%")
        self.assertEqual(parts[0]["description"], "10k Ohm Chip Resistor")

        # Part 102 has a name -> Named using the part name
        self.assertEqual(parts[1]["id"], "102")
        self.assertEqual(parts[1]["name"], "1k 0805 5%")
        self.assertEqual(parts[1]["description"], "1k Ohm Resistor")

    def test_part_details_endpoint(self):
        """Verify that detailed part responses match KiCad's exact schema and mapped fields."""
        resp = requests.get(f"{self.base_url}/v1/parts/101.json", headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        details = resp.json()

        self.assertEqual(details["id"], "101")
        self.assertEqual(details["name"], "10k 0603 1%")
        self.assertEqual(details["description"], "10k Ohm Chip Resistor")
        self.assertEqual(details["symbolIdStr"], "Device:R") # Resolved symbol parameter

        fields = details["fields"]
        # Required core fields. The bridge emits the standard field keys in lower case;
        # KiCad lower-cases field names before matching them, so this is equivalent.
        self.assertEqual(fields["reference"]["value"], "R")
        self.assertEqual(fields["reference"]["visible"], "true")
        self.assertEqual(fields["value"]["value"], "10k")
        self.assertEqual(fields["value"]["visible"], "true")
        self.assertEqual(fields["footprint"]["value"], "Resistor_SMD:R_0603_1608Metric")
        self.assertEqual(fields["footprint"]["visible"], "false")
        self.assertEqual(fields["datasheet"]["value"], "https://example.com/resistor.pdf")
        self.assertEqual(fields["datasheet"]["visible"], "false")
        self.assertEqual(fields["description"]["value"], "10k Ohm Chip Resistor")

        # SKU matching IPN
        self.assertEqual(fields["SKU"]["value"], "RES-10K-0603")
        self.assertEqual(fields["SKU"]["visible"], "false")

        # Custom mapped parameters (including unit extraction)
        self.assertEqual(fields["Power Rating"]["value"], "0.1 W")
        self.assertEqual(fields["Power Rating"]["visible"], "false")
        self.assertEqual(fields["Manufacturer"]["value"], "Yageo")
        self.assertEqual(fields["Manufacturer"]["visible"], "false")

        # Ensure we didn't leak symbol/footprint parameters as custom fields
        self.assertNotIn("KiCad_Symbol", fields)
        self.assertNotIn("KiCad_Footprint", fields)

        # Blank parameter with only a unit set (no value) -> skipped by default (skip_blank_parameters)
        self.assertNotIn("Voltage Rating", fields)

        # 3. Part 102 has no symbol or footprint parameter -> Assert that it returns empty since defaults are removed
        resp = requests.get(f"{self.base_url}/v1/parts/102.json", headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        details102 = resp.json()
        self.assertEqual(details102["id"], "102")
        self.assertEqual(details102["symbolIdStr"], "")
        self.assertEqual(details102["fields"]["footprint"]["value"], "")

    def test_advanced_configurations(self):
        """Verify dynamic field renaming, whitelists, blacklists, and category depth settings."""
        import kicache

        # 1. Test parameter filtering, renaming, and require_symbol constraint
        config_data = self.__class__.config_data.copy()
        config_data["mappings"] = {
            "symbol_parameter": "KiCad_Symbol",
            "footprint_parameter": "KiCad_Footprint",
            "require_symbol": True,
            "field_renaming": {
                "IPN": "PART_NUMBER",
                "Manufacturer": "MFR"
            },
            "parameter_whitelist": ["Manufacturer", "Power Rating"],
            "parameter_blacklist": ["Power Rating"]
        }
        
        with open("test_config.json", "w", encoding="utf-8") as f:
            json.dump(config_data, f)
        kicache.load_configuration()
 
        # Check that only Part 101 is returned under category 2 because Part 102 has no symbol parameter and require_symbol is True
        cat_resp = requests.get(f"{self.base_url}/v1/parts/category/2.json", headers=self.headers)
        self.assertEqual(cat_resp.status_code, 200)
        parts = cat_resp.json()
        self.assertEqual(len(parts), 1)
        self.assertEqual(parts[0]["id"], "101")

        resp = requests.get(f"{self.base_url}/v1/parts/101.json", headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        details = resp.json()
        fields = details["fields"]
 
        # IPN renamed to PART_NUMBER instead of SKU
        self.assertEqual(fields["PART_NUMBER"]["value"], "RES-10K-0603")
        self.assertNotIn("SKU", fields)
        
        # Manufacturer renamed to MFR
        self.assertEqual(fields["MFR"]["value"], "Yageo")
        self.assertNotIn("Manufacturer", fields)

        # Power Rating is blacklisted -> excluded
        self.assertNotIn("Power Rating", fields)

        # 1b. Test skip_blank_parameters opt-out: a blank value with only a unit
        # is exported instead of being skipped
        config_data = self.__class__.config_data.copy()
        config_data["mappings"] = {
            "symbol_parameter": "KiCad_Symbol",
            "footprint_parameter": "KiCad_Footprint",
            "skip_blank_parameters": False
        }

        with open("test_config.json", "w", encoding="utf-8") as f:
            json.dump(config_data, f)
        kicache.load_configuration()

        resp = requests.get(f"{self.base_url}/v1/parts/101.json", headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        fields = resp.json()["fields"]
        self.assertIn("Voltage Rating", fields)

        # 2. Test Legacy Category Depth -1 / Flat Mode (using new min/max negative fallback)
        config_data = self.__class__.config_data.copy()
        config_data["kicad_server"] = config_data["kicad_server"].copy()
        config_data["kicad_server"]["category_min_depth"] = -1
        config_data["kicad_server"]["library_name"] = "All Parts Library"
        
        with open("test_config.json", "w", encoding="utf-8") as f:
            json.dump(config_data, f)
        kicache.load_configuration()
 
        resp = requests.get(f"{self.base_url}/v1/categories.json", headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        cats = resp.json()
        self.assertEqual(len(cats), 1)
        self.assertEqual(cats[0]["id"], "all")
        self.assertEqual(cats[0]["name"], "All Parts Library")
 
        # 3. Test Category Depth Bounds (min_depth=2, max_depth=2) - "only showing the deepest category and none of its parents"
        config_data = self.__class__.config_data.copy()
        config_data["kicad_server"] = config_data["kicad_server"].copy()
        config_data["kicad_server"]["category_min_depth"] = 2
        config_data["kicad_server"]["category_max_depth"] = 2
        
        with open("test_config.json", "w", encoding="utf-8") as f:
            json.dump(config_data, f)
        kicache.load_configuration()
 
        resp = requests.get(f"{self.base_url}/v1/categories.json", headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        cats = resp.json()
        cat_names = [c["name"] for c in cats]
        
        # Only Electronics/Resistors/SMD (depth 2) should be present
        self.assertIn("Electronics/Resistors/SMD", cat_names)
        self.assertNotIn("Electronics", cat_names) # parent (depth 0) excluded
        self.assertNotIn("Electronics/Resistors", cat_names) # parent (depth 1) excluded
        self.assertNotIn("Electronics/Capacitors", cat_names) # parent (depth 1) excluded
 
        # 4. Restore original config
        with open("test_config.json", "w", encoding="utf-8") as f:
            json.dump(self.__class__.config_data, f)
        kicache.load_configuration()

        # 5. Test cache fully disabled: neither resource type is configured to be
        # served from the cache, so is_cache_needed() collapses to False.
        config_data = self.__class__.config_data.copy()
        config_data["kicad_server"] = config_data["kicad_server"].copy()
        config_data["kicad_server"]["serve_parts_from_cache"] = False
        config_data["kicad_server"]["serve_categories_from_cache"] = False

        with open("test_config.json", "w", encoding="utf-8") as f:
            json.dump(config_data, f)
        kicache.load_configuration()
        self.assertFalse(kicache.is_cache_needed())
        kicache.DISABLE_CACHE = True

        # Query part details to trigger client execute_get
        resp = requests.get(f"{self.base_url}/v1/parts/101.json", headers=self.headers)
        self.assertEqual(resp.status_code, 200)

        # Restore configuration and cache setting
        kicache.DISABLE_CACHE = False
        with open("test_config.json", "w", encoding="utf-8") as f:
            json.dump(self.__class__.config_data, f)
        kicache.load_configuration()

    def test_decoupled_cache_polling(self):
        """Verify that serve_from_cache mode works and background sync configuration is loaded."""
        import kicache
        
        # 1. Reconfigure bridge to separate categories vs parts serve settings
        config_data = self.__class__.config_data.copy()
        config_data["kicad_server"] = config_data["kicad_server"].copy()
        config_data["kicad_server"]["serve_categories_from_cache"] = True
        config_data["kicad_server"]["serve_parts_from_cache"] = False
        config_data["kicad_server"]["poll_interval_seconds"] = 1
        config_data["inventree"] = config_data["inventree"].copy()
        config_data["inventree"]["api_delay_seconds"] = 0.01

        with open("test_config.json", "w", encoding="utf-8") as f:
            json.dump(config_data, f)
        kicache.load_configuration()

        # Assert our new helper functions are evaluated correctly
        self.assertTrue(kicache.serve_categories_from_cache())
        self.assertFalse(kicache.serve_parts_from_cache())
        # The cache is still needed overall since categories opt in, even though parts don't
        self.assertTrue(kicache.is_cache_needed())

        # 2. Query part details. Since serve_parts_from_cache is False, it will hit the network / mock server and succeed
        resp = requests.get(f"{self.base_url}/v1/parts/101.json", headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["id"], "101")

        # 3. Restore original config
        with open("test_config.json", "w", encoding="utf-8") as f:
            json.dump(self.__class__.config_data, f)
        kicache.load_configuration()

    def test_z_offline_fallback(self):
        """Verify that transparent offline caching fallback works when remote server is down."""
        # 1. Trigger online requests to populate the cache
        # (These hit the mock InvenTree server and cache the results)
        cat_resp = requests.get(f"{self.base_url}/v1/categories.json", headers=self.headers)
        self.assertEqual(cat_resp.status_code, 200)

        detail_resp = requests.get(f"{self.base_url}/v1/parts/101.json", headers=self.headers)
        self.assertEqual(detail_resp.status_code, 200)

        # 2. Shut down the mock InvenTree server to simulate going offline
        self.__class__.mock_inventree.shutdown()

        # 3. Query the same endpoints again through the bridge
        # The bridge should detect the remote is offline, fall back, and serve cached data
        cat_resp_offline = requests.get(f"{self.base_url}/v1/categories.json", headers=self.headers)
        self.assertEqual(cat_resp_offline.status_code, 200)
        self.assertEqual(cat_resp_offline.json(), cat_resp.json())

        detail_resp_offline = requests.get(f"{self.base_url}/v1/parts/101.json", headers=self.headers)
        self.assertEqual(detail_resp_offline.status_code, 200)
        self.assertEqual(detail_resp_offline.json(), detail_resp.json())

        # 4. A query for a part not in cache should raise a 500 error since remote is offline and no cache exists
        uncached_resp = requests.get(f"{self.base_url}/v1/parts/999.json", headers=self.headers)
        self.assertEqual(uncached_resp.status_code, 500)

        # 5. Clean up the database file
        db_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".inventree_cache.db")
        if os.path.exists(db_path):
            try:
                os.remove(db_path)
            except Exception as e:
                logging.warning(f"Could not clean up cache DB file: {e}")

    def test_changelog_sync(self):
        """Verify that changelog-based sync parses logs/concise correctly and purges deleted cache items."""
        import kicache
        client = kicache.InvenTreeClient()
        
        # 1. Warm up/seed cache database with a dummy part (999)
        client.cache.set("http://127.0.0.1:8091/api/part/999/", {"pk": 999, "name": "Part to delete"})
        
        # Assert it is present in cache
        self.assertIsNotNone(client.cache.get("http://127.0.0.1:8091/api/part/999/"))
        
        # 2. Test Concise summary mode parsing and sync behavior
        changelog_data = client._execute_get(
            client.base_url + "/plugin/partchangelog/logs/",
            params={"start": "2024-05-14T08:15:00Z", "concise": "true"},
            force_network=True
        )
        self.assertTrue(changelog_data.get("concise"))
        self.assertIn(999, changelog_data["summary"]["deleted"]["parts"])
        
        # Simulate the deletion purge directly using the patterns
        for part_id in changelog_data["summary"]["deleted"]["parts"]:
            client.cache.delete_pattern(f"%/api/part/{part_id}/%")
            
        # Assert deleted part is purged from cache
        self.assertIsNone(client.cache.get("http://127.0.0.1:8091/api/part/999/"))
        
        # 3. Test standard log-list parsing mode
        changelog_data_list = client._execute_get(
            client.base_url + "/plugin/partchangelog/logs/",
            params={"start": "2024-05-14T08:15:00Z", "concise": "false"},
            force_network=True
        )
        self.assertNotIn("concise", changelog_data_list)
        logs = changelog_data_list.get("logs", [])
        self.assertEqual(len(logs), 2)
        
        # Assert deleted item is correctly identified in logs
        deleted_parts = set()
        for log in logs:
            action = log.get("action")
            item_type = log.get("item_type")
            item_id = log.get("item_id")
            if action == "deleted" and item_type == "part":
                deleted_parts.add(item_id)
        self.assertIn(999, deleted_parts)

    def test_parse_jsonc(self):
        """Verify the JSONC comment-stripper tolerates line/block comments without mangling string values."""
        import kicache

        text = """{
            "url": "https://example.com/path", // trailing line comment must not eat the "//" in the URL above
            /* a block
               comment */
            "note": "contains /* not a real comment */ inside a string",
            "value": 5 // final comment, no trailing newline"""
        parsed = kicache.parse_jsonc(text + "\n}")

        self.assertEqual(parsed["url"], "https://example.com/path")
        self.assertEqual(parsed["note"], "contains /* not a real comment */ inside a string")
        self.assertEqual(parsed["value"], 5)

    def test_config_generation(self):
        """Verify that the embedded DEFAULT_CONFIG_TEMPLATE is correctly generated via --init."""
        import kicache
        test_gen_path = "test_generated_config.json"
        if os.path.exists(test_gen_path):
            os.remove(test_gen_path)
            
        try:
            # Manually simulate --init invocation
            kicache.CONFIG_PATH = test_gen_path
            # Write embedded template
            with open(test_gen_path, "w", encoding="utf-8") as f:
                f.write(kicache.DEFAULT_CONFIG_TEMPLATE)
                
            # Verify the file exists and is valid JSONC (comments + JSON) matching default parameters
            self.assertTrue(os.path.exists(test_gen_path))
            with open(test_gen_path, "r", encoding="utf-8") as f:
                loaded = kicache.parse_jsonc(f.read())
                
            self.assertIn("inventree", loaded)
            self.assertEqual(loaded["inventree"]["url"], "http://your-inventree-server-url/")
            self.assertEqual(loaded["kicad_server"]["port"], 8010)
        finally:
            kicache.CONFIG_PATH = "test_config.json"
            if os.path.exists(test_gen_path):
                os.remove(test_gen_path)


if __name__ == "__main__":
    unittest.main()
