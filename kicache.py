#!/usr/bin/env python3
"""
KiCad 10 InvenTree HTTP Library Bridge
Exposes a local REST API that maps InvenTree categories, parts, and parameters
into the format expected by KiCad's HTTP Library interface (KiCad 8.0+ / 10).
"""

import os
import sys
import json
import logging
import traceback
import http.server
import urllib.parse
import sqlite3
import threading
import time

# Set up logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
)

# Robust import of requests
try:
    import requests
except ImportError:
    logging.critical("The 'requests' package is required. Please install it using: pip install requests")
    sys.exit(1)

DEFAULT_CONFIG_TEMPLATE = """{
  // Connection details for the remote InvenTree server this bridge reads from.
  "inventree": {
    "url": "http://your-inventree-server-url/", // Root URL of your InvenTree server, including trailing slash
    "token": "your-inventree-token-here", // Personal API token, from your InvenTree user profile
    "api_delay_seconds": 0.05, // Delay (seconds) before each InvenTree API request, to avoid hammering the server
    "read_timeout": 30 // Seconds to wait for an InvenTree API response before treating it as unreachable
  },
  // The local HTTP server that KiCad itself talks to, and how it behaves.
  "kicad_server": {
    "host": "127.0.0.1", // Local address the bridge listens on; keep as loopback unless KiCad connects from another machine
    "port": 8010, // Local port the bridge listens on; must match the port used in the .kicad_httplib file
    "token": "your_optional_local_kicad_token_here", // Shared secret KiCad must send as "Authorization: Token <this>"; leave blank to disable auth
    "library_name": "InvenTree HTTP Library", // Name shown for this library in KiCad's Symbol Chooser
    "library_description": "Bridge library exposing InvenTree parts catalog to KiCad 10", // Description shown alongside the library name
    "cascade_parts": false, // Whether a category's part list also includes parts from its nested subcategories
    "category_min_depth": null, // Shallowest category depth to expose; -1 flattens everything into one list, null means no lower bound
    "category_max_depth": null, // Deepest category depth to expose; -1 flattens everything, 0 shows only top-level categories, null means no upper bound
    "serve_parts_from_cache": false, // true = serve part lists/details straight from the local cache (fast, works offline); false = always query InvenTree live
    "serve_categories_from_cache": false, // Same as serve_parts_from_cache, but for the category list. If both this and serve_parts_from_cache are false, the local cache is not used at all
    "poll_interval_seconds": 60, // How often the background thread polls InvenTree for changes to refresh the cache; <= 0 disables polling
    "full_refresh_age_days": 7 // If the cache hasn't been refreshed in this many days, do a full re-sync instead of an incremental one on startup
  },
  // Controls how InvenTree parts and parameters are translated into KiCad symbol fields.
  "mappings": {
    "symbol_parameter": "kicad_Symbol", // InvenTree parameter name holding the KiCad symbol reference (e.g. "Device:R")
    "footprint_parameter": "kicad_Footprint", // InvenTree parameter name holding the KiCad footprint reference
    "reference_parameter": "kicad_Reference", // InvenTree parameter name holding the reference designator prefix (e.g. "R", "C", "U")
    "value_parameter": ["kicad_Value", "Resistance", "Capacitance", "Inductance"], // Parameter name(s) tried in order for the symbol's Value field; falls back to the part name if none match
    "require_symbol": false, // If true, parts with no resolved symbol are hidden from KiCad's library lists entirely
    "field_renaming": {
      "IPN": "SKU" // Rename InvenTree's IPN parameter to a KiCad field named SKU
    },
    "parameter_whitelist": [], // If non-empty, only these parameters (case-insensitive) are exported as custom KiCad fields
    "parameter_blacklist": [], // These parameters (case-insensitive) are never exported as custom KiCad fields
    "skip_blank_parameters": true // If true, a parameter with no value set in InvenTree is omitted rather than exported as a bare unit (e.g. "V")
  }
}
"""

# Global Configuration
CONFIG = {}
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(SCRIPT_DIR, "config.json")
CACHE_PATH = os.path.join(SCRIPT_DIR, ".inventree_cache.db")
DISABLE_CACHE = False


def parse_jsonc(text):
    """Parse JSON that may contain '//' and '/* */' comments outside of string literals."""
    result = []
    i, n = 0, len(text)
    in_string = False
    escape = False
    while i < n:
        c = text[i]
        if in_string:
            result.append(c)
            if escape:
                escape = False
            elif c == '\\':
                escape = True
            elif c == '"':
                in_string = False
            i += 1
            continue

        if c == '"':
            in_string = True
            result.append(c)
            i += 1
        elif c == '/' and i + 1 < n and text[i + 1] == '/':
            i += 2
            while i < n and text[i] != '\n':
                i += 1
        elif c == '/' and i + 1 < n and text[i + 1] == '*':
            i += 2
            while i + 1 < n and not (text[i] == '*' and text[i + 1] == '/'):
                i += 1
            i += 2
        else:
            result.append(c)
            i += 1

    return json.loads("".join(result))


def load_configuration():
    """Load configuration from config.json, falling back to template guidance if missing.

    Comments ('//' and '/* */', outside of string literals) are permitted and stripped
    before parsing, so config.json can be annotated like the generated template.
    """
    global CONFIG
    if not os.path.exists(CONFIG_PATH):
        template_path = os.path.join(SCRIPT_DIR, "config.json.template")
        logging.error(f"Configuration file not found at '{CONFIG_PATH}'!")
        if os.path.exists(template_path):
            logging.info(f"Please copy '{template_path}' to '{CONFIG_PATH}' and fill in your credentials.")
        sys.exit(1)

    try:
        with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
            CONFIG = parse_jsonc(f.read())
        logging.info("Configuration successfully loaded.")
    except Exception as e:
        logging.critical(f"Failed to parse configuration: {e}")
        sys.exit(1)


def serve_parts_from_cache():
    """Return whether part-related data should be served from the local offline cache."""
    return bool(CONFIG.get("kicad_server", {}).get("serve_parts_from_cache", False))


def serve_categories_from_cache():
    """Return whether category-related data should be served from the local offline cache."""
    return bool(CONFIG.get("kicad_server", {}).get("serve_categories_from_cache", False))


def is_cache_needed():
    """Whether the on-disk cache is needed at all.

    The cache only exists to support serving parts and/or categories straight from it,
    so if neither is configured to do so, there is nothing for it to do.
    """
    return serve_parts_from_cache() or serve_categories_from_cache()


class LocalCache:
    """SQLite-based transparent cache manager for InvenTree API responses."""

    def __init__(self, db_path=None):
        if db_path is None:
            db_path = CACHE_PATH
        self.db_path = db_path
        self._lock = threading.Lock()
        if not DISABLE_CACHE:
            self.init_db()

    def _connect(self):
        """Open a SQLite connection with pragmas tuned for low-latency local caching.

        synchronous=NORMAL is a per-connection setting (unlike journal_mode, which is
        persisted in the file), so it has to be re-applied on every connect() call.
        """
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def init_db(self):
        """Initialize the cache database schema."""
        with self._lock:
            conn = self._connect()
            try:
                cursor = conn.cursor()
                # WAL mode allows concurrent readers and cheaper commits; it's stored
                # in the database file itself, so this only needs to happen once.
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS api_cache (
                        key TEXT PRIMARY KEY,
                        response_json TEXT,
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                conn.commit()
            finally:
                conn.close()

    def get(self, key):
        """Retrieve a cached JSON response by key."""
        if DISABLE_CACHE:
            return None
        with self._lock:
            conn = self._connect()
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT response_json FROM api_cache WHERE key = ?", (key,))
                row = cursor.fetchone()
                if row:
                    return json.loads(row[0])
                return None
            except Exception as e:
                logging.error(f"Failed to read from cache: {e}")
                return None
            finally:
                conn.close()

    def set(self, key, data):
        """Store or update a JSON response in the cache."""
        if DISABLE_CACHE:
            return
        with self._lock:
            conn = self._connect()
            try:
                cursor = conn.cursor()
                cursor.execute("""
                    INSERT INTO api_cache (key, response_json, updated_at)
                    VALUES (?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(key) DO UPDATE SET
                        response_json=excluded.response_json,
                        updated_at=CURRENT_TIMESTAMP
                """, (key, json.dumps(data)))
                conn.commit()
            except Exception as e:
                logging.error(f"Failed to write to cache: {e}")
            finally:
                conn.close()

    def delete(self, key):
        """Remove a cached entry by key."""
        if DISABLE_CACHE:
            return
        with self._lock:
            conn = self._connect()
            try:
                cursor = conn.cursor()
                cursor.execute("DELETE FROM api_cache WHERE key = ?", (key,))
                conn.commit()
            except Exception as e:
                logging.error(f"Failed to delete from cache: {e}")
            finally:
                conn.close()

    def delete_pattern(self, pattern):
        """Remove cached entries that match a SQL LIKE pattern."""
        if DISABLE_CACHE:
            return
        with self._lock:
            conn = self._connect()
            try:
                cursor = conn.cursor()
                cursor.execute("DELETE FROM api_cache WHERE key LIKE ?", (pattern,))
                conn.commit()
            except Exception as e:
                logging.error(f"Failed to delete pattern from cache: {e}")
            finally:
                conn.close()


class InvenTreeClient:
    """API Client for querying the remote InvenTree instance."""

    def __init__(self):
        self.base_url = CONFIG.get("inventree", {}).get("url", "").rstrip('/')
        self.token = CONFIG.get("inventree", {}).get("token", "")
        # Coerce read_timeout to a positive number; requests rejects "" / invalid values.
        raw_timeout = CONFIG.get("inventree", {}).get("read_timeout", 30)
        try:
            self.read_timeout = float(raw_timeout)
            if self.read_timeout <= 0:
                raise ValueError
        except (TypeError, ValueError):
            logging.warning(f"Invalid 'read_timeout' value {raw_timeout!r}; falling back to 30 seconds.")
            self.read_timeout = 30
        if not self.base_url or not self.token:
            logging.critical("InvenTree url and token must be configured in config.json.")
            sys.exit(1)

        self.session = requests.Session()
        self.headers = {
            "Authorization": f"Token {self.token}",
            "Content-Type": "application/json"
        }
        self.cache = LocalCache()
        self.sync_lock = threading.Lock()
        self.last_sync_timestamp = 0.0

    def _execute_get(self, url, params=None, force_network=False):
        """Execute a GET request to the InvenTree server with transparent offline cache fallback."""
        param_str = ""
        if params:
            sorted_params = sorted((k, str(v)) for k, v in params.items())
            param_str = urllib.parse.urlencode(sorted_params)
        cache_key = f"{url}?{param_str}" if param_str else url

        # 1. Decoupled cache mode check: immediately serve from cache and never hit the network
        is_category = "/api/part/category/" in url
        use_cache = serve_categories_from_cache() if is_category else serve_parts_from_cache()

        if use_cache and not force_network:
            cached_data = self.cache.get(cache_key)
            if cached_data is not None:
                return cached_data
            else:
                logging.warning(f"Cache miss for {cache_key} in decoupled cache mode.")
                raise requests.exceptions.RequestException(f"Cache miss for {cache_key}")

        # 2. Rate limiting / API delay config before hitting the remote InvenTree API
        delay = CONFIG.get("inventree", {}).get("api_delay_seconds", 0.05)
        if delay and delay > 0:
            time.sleep(delay)

        try:
            logging.debug(f"Querying InvenTree: {url} with params {params}")
            response = self.session.get(url, headers=self.headers, params=params, timeout=self.read_timeout)
            response.raise_for_status()
            data = response.json()
            self.cache.set(cache_key, data)
            return data
        except (requests.exceptions.RequestException, requests.exceptions.HTTPError) as e:
            is_offline_or_server_error = True
            if isinstance(e, requests.exceptions.HTTPError):
                if e.response is not None and 400 <= e.response.status_code < 500:
                    is_offline_or_server_error = False

            if is_offline_or_server_error:
                cached_data = self.cache.get(cache_key)
                if cached_data is not None:
                    logging.warning(f"Remote InvenTree server is unreachable or returned error ({e}). Serving cached data transparently for {url}")
                    return cached_data

            logging.error(f"InvenTree request failed for {url}: {e}")
            raise

    def get_all_pages(self, endpoint, params=None, force_network=False):
        """Helper to fetch all results from paginated InvenTree endpoints."""
        url = f"{self.base_url}{endpoint}"
        results = []

        try:
            data = self._execute_get(url, params=params, force_network=force_network)
        except Exception as e:
            logging.error(f"InvenTree request failed for {endpoint}: {e}")
            raise

        # Handle standard limit-offset pagination (DRF results structure)
        if isinstance(data, dict) and "results" in data:
            results.extend(data["results"])
            next_url = data.get("next")
            while next_url:
                logging.debug(f"Fetching next page: {next_url}")
                try:
                    data = self._execute_get(next_url, force_network=force_network)
                    results.extend(data.get("results", []))
                    next_url = data.get("next")
                except Exception as ex:
                    logging.error(f"Failed to fetch paginated page {next_url}: {ex}")
                    raise
        elif isinstance(data, list):
            results = data
        else:
            results = [data]

        return results

    def get_categories(self, force_network=False):
        """Fetch categories and build full resolved parent-chain pathnames."""
        # Get category depth limits from config
        min_limit = CONFIG.get("kicad_server", {}).get("category_min_depth")
        max_limit = CONFIG.get("kicad_server", {}).get("category_max_depth")
        
        # Backward compatibility fallback to single category_depth
        legacy_depth = CONFIG.get("kicad_server", {}).get("category_depth")
        if min_limit is None and max_limit is None and legacy_depth is not None:
            if legacy_depth < 0:
                min_limit = -1
                max_limit = -1
            else:
                min_limit = 0
                max_limit = legacy_depth

        # If flat mode is requested (either limit is negative)
        if (min_limit is not None and min_limit < 0) or (max_limit is not None and max_limit < 0):
            library_name = CONFIG.get("kicad_server", {}).get("library_name", "InvenTree Library")
            return [{"id": "all", "name": library_name}]

        raw_cats = self.get_all_pages("/api/part/category/", force_network=force_network)
        
        # Build index mapping pk -> category details
        cats_map = {cat["pk"]: cat for cat in raw_cats}

        # Calculate depth of a category in the parent-chain tree
        def get_depth(cat_id):
            cat = cats_map.get(cat_id)
            if not cat:
                return 0
            parent_id = cat.get("parent")
            if parent_id and parent_id in cats_map:
                return 1 + get_depth(parent_id)
            return 0

        # Recursive parent path builder to satisfy dynamic full pathing requirement
        def build_path(cat_id):
            cat = cats_map.get(cat_id)
            if not cat:
                return ""
            
            # Fallback to recursively building path if pathstring is missing or empty
            if "pathstring" in cat and cat["pathstring"]:
                return cat["pathstring"]

            parent_id = cat.get("parent")
            if parent_id and parent_id in cats_map:
                return f"{build_path(parent_id)}/{cat['name']}"
            return cat["name"]

        processed_cats = []
        for cat in raw_cats:
            depth = get_depth(cat["pk"])
            if min_limit is not None and depth < min_limit:
                continue
            if max_limit is not None and depth > max_limit:
                continue

            full_path = build_path(cat["pk"])
            processed_cats.append({
                "id": str(cat["pk"]),
                "name": full_path
            })

        # Sort alphabetically by path for cleaner KiCad listing
        processed_cats.sort(key=lambda x: x["name"])
        return processed_cats

    def get_parts_by_category(self, category_id, cascade=False, force_network=False):
        """Fetch parts belonging to a category, naming each by its part name (falling back to IPN)."""
        if category_id == "all":
            # Show all parts in the single category mode
            raw_parts = self.get_all_pages("/api/part/", force_network=force_network)
        else:
            # Force cascade to True as requested: "In all cases categories should contain all parts within them and all their children."
            params = {"category": category_id, "cascade": "true"}
            raw_parts = self.get_all_pages("/api/part/", params=params, force_network=force_network)
        
        require_symbol = CONFIG.get("mappings", {}).get("require_symbol", False)
        # Cached details are disk reads, not network calls, so it's safe to merge the
        # full per-part shape (fields, symbolIdStr, etc.) into the listing here. This is
        # what lets KiCad populate the chooser from one category request instead of
        # falling back to fetching every part individually.
        merge_details = serve_parts_from_cache()

        processed_parts = []
        for part in raw_parts:
            ipn = part.get("IPN") or part.get("ipn") or ""
            ipn = ipn.strip()

            # Name by the part name, falling back to IPN only when the name is empty
            name = part.get("name", "") if part.get("name", "") else ipn

            details = None
            if require_symbol:
                try:
                    details = self.get_part_details(part["pk"], force_network=force_network)
                    if not details or not details.get("symbolIdStr"):
                        continue
                except Exception as e:
                    logging.warning(f"Could not verify symbol presence for part {part['pk']}: {e}")
                    continue
            elif merge_details:
                try:
                    details = self.get_part_details(part["pk"], force_network=force_network)
                except Exception as e:
                    logging.warning(f"Could not fetch cached details for part {part['pk']}: {e}")

            part_entry = {
                "id": str(part["pk"]),
                "name": name,
                "description": part.get("description") or "",
                "keywords": str(part.get("keywords") or "")
            }
            if details:
                part_entry.update(details)

            processed_parts.append(part_entry)

        return processed_parts

    def get_part_details(self, part_id, force_network=False):
        """Fetch full details and parameters for a single part and map to KiCad."""
        url = f"{self.base_url}/api/part/{part_id}/"
        part = self._execute_get(url, force_network=force_network)

        # 2. Fetch parameters with nested template details, supporting both InvenTree 1.3+ and older versions
        try:
            parameters = self.get_all_pages("/api/parameter/", params={"model_id": part_id, "model_type": "part.part"}, force_network=force_network)
        except Exception as he:
            logging.info(f"Failed to query generalized parameters: {he}. Falling back to old /api/part/parameter/ route.")
            parameters = self.get_all_pages("/api/part/parameter/", params={"part": part_id}, force_network=force_network)

        # 3. Resolve symbol and footprint using exact and fuzzy matching
        symbol = None
        footprint = None

        symbol_param_name = CONFIG.get("mappings", {}).get("symbol_parameter", "KiCad_Symbol").lower().strip()
        footprint_param_name = CONFIG.get("mappings", {}).get("footprint_parameter", "KiCad_Footprint").lower().strip()

        # Exact and normalized search
        for param in parameters:
            template = param.get("template_detail", {})
            param_name = template.get("name", "").lower().strip()
            val = str(param.get("data", "")).strip()
            if not val:
                continue

            if param_name == symbol_param_name or param_name in ["kicad_symbol", "symbol", "kicad-symbol"]:
                symbol = val
            elif param_name == footprint_param_name or param_name in ["kicad_footprint", "footprint", "kicad-footprint"]:
                footprint = val

        # Fuzzy search if still missing
        if not symbol:
            for param in parameters:
                template = param.get("template_detail", {})
                param_name = template.get("name", "").lower()
                val = str(param.get("data", "")).strip()
                if "symbol" in param_name and val:
                    symbol = val
                    break

        if not footprint:
            for param in parameters:
                template = param.get("template_detail", {})
                param_name = template.get("name", "").lower()
                val = str(param.get("data", "")).strip()
                if "footprint" in param_name and val:
                    footprint = val
                    break

        resolved_symbol = symbol if symbol else ""
        resolved_footprint = footprint if footprint else ""

        # 4. Resolve core KiCad fields
        # Value mapping — value_parameter may be a string or ordered list of parameter names
        raw_value_param = CONFIG.get("mappings", {}).get("value_parameter", "Value")
        value_param_names = [raw_value_param] if isinstance(raw_value_param, str) else raw_value_param
        value_param_names_lower = [n.lower().strip() for n in value_param_names]

        value_val = ""
        for candidate in value_param_names_lower:
            for param in parameters:
                template = param.get("template_detail", {})
                param_name = template.get("name", "").lower().strip()
                if param_name == candidate:
                    value_val = str(param.get("data", "")).strip()
                    break
            if value_val:
                break

        # Fallback to part name if no value parameter matched
        if not value_val:
            value_val = part.get("name", "")

        # Datasheet mapping (using part's standard 'link' field or parameter fallback)
        datasheet_val = part.get("link") or ""
        for param in parameters:
            template = param.get("template_detail", {})
            param_name = template.get("name", "").lower().strip()
            if param_name in ["datasheet", "link", "kicad_datasheet"]:
                val = str(param.get("data", "")).strip()
                if val:
                    datasheet_val = val
                    break

        # Keywords — use InvenTree's native part keywords field directly
        keywords_val = str(part.get("keywords") or "")

        # 5. Populate fields dictionary (all values must be strings)
        # Apply generic field renaming map from configuration
        renaming_map = CONFIG.get("mappings", {}).get("field_renaming", {})
        norm_renaming = {k.lower().strip(): v.strip() for k, v in renaming_map.items()}

        ipn_field_name = norm_renaming.get("ipn", "SKU")
        ipn_val = part.get("IPN") or part.get("ipn") or ""
        ipn_val = ipn_val.strip()

        # Extract Reference designator parameter (e.g. R, C, U) from InvenTree and make it visible
        reference_param_name = CONFIG.get("mappings", {}).get("reference_parameter", "Reference").lower().strip()
        reference_val = ""
        for param in parameters:
            template = param.get("template_detail", {})
            param_name = template.get("name", "").lower().strip()
            if param_name == reference_param_name or param_name in ["reference", "refdes", "reference_designator", "reference designator"]:
                reference_val = str(param.get("data", "")).strip()
                break

        fields = {
            "reference": {"value": str(reference_val), "visible": "true"},
            "value": {"value": str(value_val), "visible": "true"},
            "footprint": {"value": str(resolved_footprint), "visible": "false"},
            "datasheet": {"value": str(datasheet_val), "visible": "false"},
            "description": {"value": str(part.get("description") or ""), "visible": "false"},
            "keywords": {"value": keywords_val, "visible": "false"}
        }

        # Set renamed IPN field (defaulting to SKU)
        fields[ipn_field_name] = {"value": str(ipn_val), "visible": "false"}

        # Add all other parameters as custom KiCad fields
        for param in parameters:
            template = param.get("template_detail", {})
            param_name = template.get("name", "")
            norm_name = param_name.lower().strip()

            # Skip already handled symbol/footprint/value/reference properties
            # Skip renamed IPN field name and generic "sku" to prevent duplication
            cfg_symbol = CONFIG.get("mappings", {}).get("symbol_parameter", "Symbol").lower().strip()
            cfg_footprint = CONFIG.get("mappings", {}).get("footprint_parameter", "Footprint").lower().strip()
            cfg_reference = CONFIG.get("mappings", {}).get("reference_parameter", "Reference").lower().strip()

            ipn_renamed_lower = ipn_field_name.lower()
            skipped_names = [
                "kicad_symbol", "symbol", "kicad-symbol",
                "kicad_footprint", "footprint", "kicad-footprint",
                "value", "sku", "reference", "ipn", ipn_renamed_lower,
                cfg_symbol, cfg_footprint, cfg_reference,
                *value_param_names_lower
            ]
            if norm_name in skipped_names:
                continue

            # Apply blacklist and whitelist filtering (case-insensitive)
            whitelist = [w.lower().strip() for w in CONFIG.get("mappings", {}).get("parameter_whitelist", [])]
            blacklist = [b.lower().strip() for b in CONFIG.get("mappings", {}).get("parameter_blacklist", [])]

            if blacklist and norm_name in blacklist:
                continue
            if whitelist and norm_name not in whitelist:
                continue

            val = param.get("data", param.get("data_numeric", ""))
            units = template.get("units", "")
            val_str = str(val).strip()

            # A bare unit with no actual value (e.g. "" + "V") is not a real value,
            # so skip it here before the unit gets appended and makes it look populated.
            skip_blank = CONFIG.get("mappings", {}).get("skip_blank_parameters", True)
            if skip_blank and not val_str:
                continue

            if units:
                units_str = str(units).strip()
                if not val_str.endswith(units_str):
                    val_str = f"{val_str} {units_str}"

            # Apply custom parameter renaming if mapped in field_renaming
            display_name = norm_renaming.get(norm_name, param_name)
            note = param.get("note", "") or ""
            visible = "true" if "#visible" in note else "false"
            fields[display_name] = {"value": val_str, "visible": visible}

        # Return standardized KiCad part object.
        # Name by the part name, falling back to IPN only when the name is empty.
        ipn = part.get("IPN") or part.get("ipn") or ""
        part_name = part.get("name", "") if part.get("name", "") else ipn.strip()

        return {
            "id": str(part["pk"]),
            "name": part_name,
            # KiCad reads the symbol description and keywords from these top-level
            # keys (via setPartIdNameAndMetadata -> SetDescription/SetKeyWords), which
            # run AFTER the fields loop and overwrite any Description/Keywords field.
            # They must be present at the top level or KiCad blanks them out.
            "description": str(part.get("description") or ""),
            "keywords": keywords_val,
            "symbolIdStr": resolved_symbol,
            "exclude_from_bom": "False",
            "exclude_from_board": "False",
            "exclude_from_sim": "False",
            "fields": fields
        }

    def _perform_full_sync(self):
        """Helper to perform a full sync forcing network retrieval based on active decoupled configurations."""
        # 1. Fetch categories if categories caching is enabled
        categories = []
        if serve_categories_from_cache():
            logging.info("Pre-fetching categories...")
            try:
                categories = self.get_categories(force_network=True)
            except Exception as e:
                logging.warning(f"Failed to pre-fetch categories: {e}")
        
        # 2. Fetch parts and part details ONLY if parts caching is enabled
        if serve_parts_from_cache():
            logging.info("Pre-fetching all parts list...")
            try:
                all_parts = self.get_all_pages("/api/part/", force_network=True)
            except Exception as e:
                logging.warning(f"Failed to pre-fetch all parts: {e}")
                all_parts = []

            logging.info(f"Pre-fetching details and parameters for {len(all_parts)} parts...")
            for i, part in enumerate(all_parts):
                part_id = part.get("pk")
                if part_id:
                    try:
                        self.get_part_details(part_id, force_network=True)
                    except Exception as e:
                        logging.warning(f"Failed to pre-fetch details for part {part_id}: {e}")
                if i > 0 and i % 50 == 0:
                    logging.info(f"Pre-fetched details for {i}/{len(all_parts)} parts...")

            # 3. Pre-fetch parts by category list for each category
            if categories:
                logging.info(f"Pre-fetching part lists for {len(categories)} categories...")
                cascade = CONFIG.get("kicad_server", {}).get("cascade_parts", False)
                for cat in categories:
                    cat_id = cat.get("id")
                    if cat_id:
                        try:
                            self.get_parts_by_category(cat_id, cascade=cascade, force_network=True)
                        except Exception as e:
                            logging.warning(f"Failed to pre-fetch parts list for category {cat_id}: {e}")

    def sync_changelog(self, force=False):
        """Poll the InvenTree changelog endpoint to incrementally update local cache."""
        if DISABLE_CACHE:
            return

        now = time.time()
        # Avoid running syncs more than once every 1.5 seconds to prevent spamming InvenTree during multiple rapid KiCad requests
        if not force and (now - self.last_sync_timestamp < 1.5):
            return

        with self.sync_lock:
            # Recheck timestamp under lock
            if not force and (now - self.last_sync_timestamp < 1.5):
                return

            # Retrieve last poll time from cache database
            last_poll_time = self.cache.get("changelog_last_poll_time")
            if not last_poll_time:
                import datetime
                last_poll_time = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

            import datetime
            current_poll_time = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            logging.info(f"Polling InvenTree for changes since {last_poll_time}...")

            try:
                # Attempt to use the InvenTree custom changelog plugin endpoint
                use_changelog = False
                changelog_data = None
                try:
                    # Request concise changelog summary first
                    changelog_data = self._execute_get(
                        f"{self.base_url}/plugin/partchangelog/logs/", 
                        params={"start": last_poll_time, "concise": "true"}, 
                        force_network=True
                    )
                    use_changelog = True
                except Exception as ex:
                    logging.info(f"Custom changelog plugin endpoint not available ({ex}). Falling back to standard incremental polling.")

                if use_changelog and changelog_data is not None:
                    # 1. Process custom changelog plugin response
                    changed_parts = set()
                    changed_categories = set()
                    deleted_parts = set()
                    deleted_categories = set()

                    if isinstance(changelog_data, dict) and changelog_data.get("concise") is True:
                        summary = changelog_data.get("summary", {})
                        
                        # 1. Gather changed parts (supporting both new 'updated' format and legacy 'created/saved' format)
                        for part_id in summary.get("updated", {}).get("parts", []):
                            changed_parts.add(int(part_id))
                        for part_id in summary.get("created", {}).get("parts", []):
                            changed_parts.add(int(part_id))
                        for part_id in summary.get("saved", {}).get("parts", []):
                            changed_parts.add(int(part_id))

                        # 2. Gather changed categories
                        for cat_id in summary.get("updated", {}).get("categories", []):
                            changed_categories.add(int(cat_id))
                        for cat_id in summary.get("created", {}).get("categories", []):
                            changed_categories.add(int(cat_id))
                        for cat_id in summary.get("saved", {}).get("categories", []):
                            changed_categories.add(int(cat_id))
                            
                        # 3. Gather deleted parts/categories
                        for part_id in summary.get("deleted", {}).get("parts", []):
                            deleted_parts.add(int(part_id))
                        for cat_id in summary.get("deleted", {}).get("categories", []):
                            deleted_categories.add(int(cat_id))
                    else:
                        # Fallback: Parse logs array directly if standard logs format is returned
                        logs = []
                        if isinstance(changelog_data, dict):
                            logs = changelog_data.get("logs", [])
                        elif isinstance(changelog_data, list):
                            logs = changelog_data
                        
                        for log in logs:
                            item_type = str(log.get("item_type", "")).lower()
                            item_id = log.get("item_id")
                            rel_part = log.get("related_part_id")
                            rel_cat = log.get("related_category_id")
                            action = str(log.get("action", "")).lower()

                            if action == "deleted":
                                if item_type == "part" and item_id:
                                    deleted_parts.add(int(item_id))
                                elif item_type == "partcategory" and item_id:
                                    deleted_categories.add(int(item_id))
                            else:
                                if item_type == "partcategory" and item_id:
                                    changed_categories.add(int(item_id))
                                elif item_type == "part" and item_id:
                                    changed_parts.add(int(item_id))
                            
                            if rel_part:
                                changed_parts.add(int(rel_part))
                            if rel_cat:
                                changed_categories.add(int(rel_cat))

                    # Perform caching sync and purges only for the elements changed!
                    if not changed_parts and not changed_categories and not deleted_parts and not deleted_categories:
                        logging.info("No changelog events detected. Cache is fully up-to-date.")
                    else:
                        logging.info(
                            f"Changelog sync details: changed_parts={list(changed_parts)}, "
                            f"changed_categories={list(changed_categories)}, "
                            f"deleted_parts={list(deleted_parts)}, "
                            f"deleted_categories={list(deleted_categories)}"
                        )

                        # Trace categories containing deleted parts BEFORE purging them from cache
                        deleted_part_categories = set()
                        for part_id in deleted_parts:
                            try:
                                cached_part = self.cache.get(f"{self.base_url}/api/part/{part_id}/")
                                if cached_part and isinstance(cached_part, dict):
                                    cat_info = cached_part.get("category")
                                    if isinstance(cat_info, dict):
                                        cat_id = cat_info.get("pk")
                                    else:
                                        cat_id = cat_info
                                    if cat_id:
                                        deleted_part_categories.add(int(cat_id))
                                        logging.info(f"Traced deleted part {part_id} to category {cat_id} in cache before purge.")
                            except Exception as ex:
                                logging.warning(f"Could not trace category for deleted part {part_id}: {ex}")

                        # Purge deleted items from the local SQLite cache
                        for part_id in deleted_parts:
                            logging.info(f"Purging deleted part {part_id} from cache...")
                            self.cache.delete_pattern(f"%/api/part/{part_id}/%")
                        for cat_id in deleted_categories:
                            logging.info(f"Purging deleted category {cat_id} from cache...")
                            self.cache.delete_pattern(f"%/api/part/category/{cat_id}/%")

                        # Refresh Categories if active and categories changed (or categories deleted)
                        categories = []
                        if serve_categories_from_cache():
                            if changed_categories or deleted_categories:
                                logging.info("Refreshing categories cache...")
                                try:
                                    categories = self.get_categories(force_network=True)
                                except Exception as ce:
                                    logging.error(f"Failed to refresh categories: {ce}")
                            else:
                                # Retrieve currently cached categories
                                cached_cats = self.cache.get(self.base_url + "/api/part/category/")
                                categories = cached_cats if isinstance(cached_cats, list) else []

                        # Refresh Parts details if active and parts changed
                        if serve_parts_from_cache() and (changed_parts or changed_categories or deleted_part_categories):
                            # Ensure we have the full categories map for ancestor resolution
                            if not categories:
                                try:
                                    categories = self.get_categories(force_network=True)
                                except Exception as ce:
                                    logging.warning(f"Failed to retrieve categories for ancestor tracing: {ce}")
                                    categories = []

                            categories_to_refresh = set()

                            # 1. Trace and refresh for changed parts
                            for part_id in sorted(changed_parts):
                                try:
                                    part_detail = self.get_part_details(part_id, force_network=True)
                                    logging.info(f"Updated cache for part {part_id} ({part_detail.get('name', 'Unknown')})")
                                    
                                    cat_info = part_detail.get("category")
                                    if isinstance(cat_info, dict):
                                        cat_id = cat_info.get("pk")
                                    else:
                                        cat_id = cat_info
                                    if cat_id:
                                        cat_id_int = int(cat_id)
                                        categories_to_refresh.add(cat_id_int)
                                        
                                        # Resolve all ancestor category IDs recursively to refresh parent list caches
                                        curr_id = cat_id_int
                                        while curr_id:
                                            parent_id = None
                                            for c in categories:
                                                if c.get("id") and int(c.get("id")) == curr_id:
                                                    p = c.get("parent")
                                                    if p:
                                                        parent_id = int(p)
                                                    break
                                            if parent_id:
                                                categories_to_refresh.add(parent_id)
                                                curr_id = parent_id
                                            else:
                                                break
                                except Exception as pe:
                                    logging.error(f"Failed to update cache for changed part {part_id}: {pe}")
                            
                            # 2. Trace and refresh for changed categories directly
                            for cat_id in changed_categories:
                                try:
                                    cat_id_int = int(cat_id)
                                    categories_to_refresh.add(cat_id_int)
                                    
                                    # Resolve all ancestor category IDs recursively to refresh parent list caches
                                    curr_id = cat_id_int
                                    while curr_id:
                                        parent_id = None
                                        for c in categories:
                                            if c.get("id") and int(c.get("id")) == curr_id:
                                                p = c.get("parent")
                                                if p:
                                                    parent_id = int(p)
                                                break
                                        if parent_id:
                                            categories_to_refresh.add(parent_id)
                                            curr_id = parent_id
                                        else:
                                            break
                                except Exception as ce:
                                    logging.error(f"Failed to trace ancestors for changed category {cat_id}: {ce}")

                            # 3. Trace and refresh for categories that had deleted parts
                            for cat_id in deleted_part_categories:
                                try:
                                    cat_id_int = int(cat_id)
                                    categories_to_refresh.add(cat_id_int)
                                    
                                    # Resolve all ancestor category IDs recursively to refresh parent list caches
                                    curr_id = cat_id_int
                                    while curr_id:
                                        parent_id = None
                                        for c in categories:
                                            if c.get("id") and int(c.get("id")) == curr_id:
                                                p = c.get("parent")
                                                if p:
                                                    parent_id = int(p)
                                                break
                                        if parent_id:
                                            categories_to_refresh.add(parent_id)
                                            curr_id = parent_id
                                        else:
                                            break
                                except Exception as ce:
                                    logging.error(f"Failed to trace ancestors for category {cat_id} of deleted part: {ce}")
                            
                            # Refresh general lists
                            self.get_all_pages("/api/part/", force_network=True)
                            
                            # Refresh category lists for categories containing changed parts, changed categories, or deleted parts
                            if categories_to_refresh:
                                cascade = CONFIG.get("kicad_server", {}).get("cascade_parts", False)
                                for cat_id in sorted(categories_to_refresh):
                                    try:
                                        self.get_parts_by_category(cat_id, cascade=cascade, force_network=True)
                                    except Exception as ce:
                                        logging.warning(f"Failed to refresh parts list for category {cat_id}: {ce}")

                        logging.info("Changelog-based cache sync completed successfully!")

                else:
                    # 2. Standard Polling fallback loop
                    # Continually poll and keep categories up to date in cache
                    categories = []
                    if serve_categories_from_cache():
                        logging.info("Polling categories list to keep cache up to date...")
                        try:
                            categories = self.get_categories(force_network=True)
                        except Exception as e:
                            logging.error(f"Failed to poll categories: {e}")
                    
                    # Only poll and update parts cache if serve_parts_from_cache is true
                    if serve_parts_from_cache():
                        updated_parts = self.get_all_pages("/api/part/", params={"updated_after": last_poll_time}, force_network=True)
                        
                        if updated_parts:
                            logging.info(f"Detected {len(updated_parts)} updated/new parts since {last_poll_time}. Incremental sync started...")
                            
                            # Fetch details and parameters for the changed parts
                            for part in updated_parts:
                                part_id = part.get("pk")
                                if part_id:
                                    try:
                                        self.get_part_details(part_id, force_network=True)
                                        logging.info(f"Updated cache for part {part_id} ({part.get('name')})")
                                    except Exception as pe:
                                        logging.error(f"Failed to update cache for part {part_id}: {pe}")
                            
                            # Refresh general lists
                            logging.info("Refreshing general parts lists caches...")
                            self.get_all_pages("/api/part/", force_network=True)
                            
                            # Refresh category lists
                            cascade = CONFIG.get("kicad_server", {}).get("cascade_parts", False)
                            for cat in categories:
                                cat_id = cat.get("id")
                                if cat_id:
                                    try:
                                        self.get_parts_by_category(cat_id, cascade=cascade, force_network=True)
                                    except Exception as ce:
                                        logging.warning(f"Failed to refresh parts list for category {cat_id}: {ce}")
                                        
                            logging.info("Incremental cache sync completed successfully!")
                        else:
                            logging.info("No parts have been updated. Cache is fully up-to-date.")
                    else:
                        logging.debug("Part info caching is not active. Skipping part polling.")

                # Save new timestamp
                self.cache.set("changelog_last_poll_time", current_poll_time)
                self.last_sync_timestamp = time.time()
            except Exception as e:
                logging.error(f"Background polling failed: {e}. Will retry on next interval.")

    def warm_up_cache(self):
        """On startup, apply changelog delta since last run (or full sync if cache is empty), then enter polling loop."""
        if DISABLE_CACHE:
            logging.info("Offline caching is disabled. Skipping background cache warm-up and sync thread.")
            return

        import datetime

        last_poll_time = self.cache.get("changelog_last_poll_time")
        full_refresh_age_days = CONFIG.get("kicad_server", {}).get("full_refresh_age_days", 7)

        cache_is_stale = False
        if last_poll_time:
            try:
                last_dt = datetime.datetime.strptime(last_poll_time, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
                age = datetime.datetime.now(datetime.timezone.utc) - last_dt
                if full_refresh_age_days is not None and full_refresh_age_days > 0 and age.days >= full_refresh_age_days:
                    logging.info(f"Cache is {age.days} days old (threshold: {full_refresh_age_days} days). Triggering full refresh.")
                    cache_is_stale = True
            except Exception:
                cache_is_stale = True

        if not last_poll_time or cache_is_stale:
            now_str = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            self.cache.set("changelog_last_poll_time", now_str)
            logging.info("Starting full cache warm-up...")
            try:
                self._perform_full_sync()
                logging.info("Full cache warm-up completed successfully.")
            except Exception as e:
                logging.error(f"Error during full cache warm-up: {e}")
        else:
            # Cache is recent: only fetch delta since last recorded poll time
            logging.info("Cache present. Applying changelog delta since last shutdown...")
            try:
                self.sync_changelog(force=True)
                logging.info("Startup delta sync completed.")
            except Exception as e:
                logging.error(f"Error during startup delta sync: {e}")

        # Now enter the indefinite polling loop!
        poll_interval = CONFIG.get("kicad_server", {}).get("poll_interval_seconds", 60)
        if poll_interval <= 0:
            logging.info("Background cache sync polling is disabled (poll_interval_seconds <= 0).")
            return

        logging.info(f"Background cache sync polling thread started. Polling interval: {poll_interval} seconds.")
        
        while True:
            time.sleep(poll_interval)
            try:
                self.sync_changelog()
            except Exception as e:
                logging.error(f"Background polling failed: {e}")



_CLIENT = None
_CLIENT_LOCK = threading.Lock()


def get_client():
    """Return the shared InvenTreeClient singleton, creating it on first use.

    Reused across every request instead of building a fresh InvenTreeClient (and
    its LocalCache, which re-runs a CREATE TABLE + commit) per HTTP request.
    """
    global _CLIENT
    if _CLIENT is None:
        with _CLIENT_LOCK:
            if _CLIENT is None:
                _CLIENT = InvenTreeClient()
    return _CLIENT


class KiCadHTTPRequestHandler(http.server.BaseHTTPRequestHandler):
    """HTTP Request Handler implementing the KiCad 10 HTTP Library API."""

    # Keep the underlying TCP connection alive across requests instead of
    # forcing a fresh handshake (the BaseHTTPRequestHandler default is HTTP/1.0,
    # i.e. "Connection: close") for every single API call KiCad makes.
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        # Route standard server log to python logging module
        logging.info(f"{self.client_address[0]} - {format % args}")

    def authorize(self):
        """Validate optional token authentication."""
        expected_token = CONFIG.get("kicad_server", {}).get("token", "").strip()
        if not expected_token:
            return True

        auth_header = self.headers.get("Authorization") or self.headers.get("AUTHORIZATION")
        if not auth_header:
            self.send_error_json(401, "Unauthorized", "Authorization token required.")
            return False

        parts = auth_header.split()
        if len(parts) != 2 or parts[0].lower() != "token":
            self.send_error_json(401, "Unauthorized", "Invalid Authorization header format. Use 'Token <token>'.")
            return False

        provided_token = parts[1].strip()
        if provided_token != expected_token:
            self.send_error_json(401, "Unauthorized", "Invalid local library access token.")
            return False

        return True

    def send_json(self, data):
        """Helper to send a JSON success response."""
        try:
            payload = json.dumps(data, indent=2).encode('utf-8')
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except Exception as e:
            logging.error(f"Failed to write response: {e}")

    def send_error_json(self, status_code, error_type, message):
        """Helper to send an error message in JSON format."""
        response = {
            "error": error_type,
            "message": message
        }
        logging.warning(f"Returning error {status_code}: {error_type} - {message}")
        payload = json.dumps(response).encode('utf-8')
        
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        """Handle incoming HTTP GET requests and route appropriately."""
        if not self.authorize():
            return

        try:
            parsed_url = urllib.parse.urlparse(self.path)
            # Remove trailing slash for cleaner routing
            path = parsed_url.path.rstrip('/')
            if not path:
                path = '/'

            client = get_client()

            # 1. Discovery Endpoint
            if path in ['/', '/v1']:
                logging.info("Routing to Discovery Endpoint")
                discovery_data = {
                    "categories": "/v1/categories.json",
                    "parts": "/v1/parts"
                }
                self.send_json(discovery_data)

            # 2. Categories Endpoint
            elif path in ['/v1/categories.json', '/v1/categories']:
                logging.info("Routing to Categories Endpoint")
                categories = client.get_categories()
                self.send_json(categories)

            # 3. Parts in Category Endpoint
            elif path.startswith('/v1/parts/category/'):
                logging.info("Routing to Parts by Category Endpoint")
                subpath = path[len('/v1/parts/category/'):]
                if subpath.endswith('.json'):
                    subpath = subpath[:-len('.json')]
                
                category_id = subpath
                if not category_id:
                    self.send_error_json(400, "Bad Request", "Missing category identifier.")
                    return

                cascade = CONFIG.get("kicad_server", {}).get("cascade_parts", False)
                parts = client.get_parts_by_category(category_id, cascade=cascade)
                self.send_json(parts)

            # 4. Detailed Part Endpoint
            elif path.startswith('/v1/parts/'):
                logging.info("Routing to Part Details Endpoint")
                subpath = path[len('/v1/parts/'):]
                if subpath.endswith('.json'):
                    subpath = subpath[:-len('.json')]
                
                part_id = subpath
                if not part_id:
                    self.send_error_json(400, "Bad Request", "Missing part identifier.")
                    return

                part_details = client.get_part_details(part_id)
                self.send_json(part_details)

            # 5. Fallback Route
            else:
                self.send_error_json(404, "Not Found", f"API Route '{self.path}' is not supported.")

        except requests.HTTPError as he:
            status = he.response.status_code
            self.send_error_json(status, "InvenTree API Error", f"Remote InvenTree server returned error status {status}.")
        except Exception as e:
            logging.error(f"Unhandeld Exception: {e}")
            logging.error(traceback.format_exc())
            self.send_error_json(500, "Internal Server Error", str(e))


def main():
    """Start the local bridge server."""
    global CONFIG_PATH, CACHE_PATH, DISABLE_CACHE

    logging.info("==============================================")
    logging.info("Starting KiCad 10 InvenTree HTTP Library Bridge")
    logging.info("==============================================")
    
    import argparse
    parser = argparse.ArgumentParser(description="KiCad 10 InvenTree HTTP Library Bridge")
    parser.add_argument("-c", "--config", type=str, default=None,
                        help="Path to the JSON configuration file")
    parser.add_argument("-db", "--cache", type=str, default=None,
                        help="Path to the SQLite cache database file")
    parser.add_argument("-d", "--disable-cache", action="store_true",
                        help="Disable local transparent offline caching completely")
    parser.add_argument("--init", "--generate-config", action="store_true",
                        help="Generate a default config.json file with default values and exit")
    parser.add_argument("--token", type=str, default=None,
                        help="KiCad server token to embed when generating a config with --init")
    parser.add_argument("--generate-lib", type=str, nargs="?", const="", default=None, metavar="OUTPUT",
                        help="Generate a KiCad .kicad_httplib file from the config; optionally specify output path")

    args = parser.parse_args()

    if args.config:
        CONFIG_PATH = os.path.abspath(args.config)
    if args.cache:
        CACHE_PATH = os.path.abspath(args.cache)
    if args.disable_cache:
        DISABLE_CACHE = True

    if args.init:
        try:
            import secrets
            token = args.token if args.token else secrets.token_hex(32)
            # Substitute the token placeholder directly in the template text (rather than
            # parsing then re-dumping as JSON) so the explanatory comments are preserved.
            config_text = DEFAULT_CONFIG_TEMPLATE.replace("your_optional_local_kicad_token_here", token)
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                f.write(config_text)
            logging.info(f"Successfully initialized default configuration file at '{CONFIG_PATH}'!")
            logging.info(f"KiCad server token: {token}")
            sys.exit(0)
        except Exception as e:
            logging.critical(f"Failed to generate configuration file at '{CONFIG_PATH}': {e}")
            sys.exit(1)

    load_configuration()

    if args.generate_lib is not None:
        try:
            kicad_cfg = CONFIG.get("kicad_server", {})
            host = kicad_cfg.get("host", "127.0.0.1")
            port = kicad_cfg.get("port", 8010)
            lib_name = kicad_cfg.get("library_name", "InvenTree HTTP Library")
            lib = {
                "meta": {"version": 1.0},
                "name": lib_name,
                "description": kicad_cfg.get("library_description", ""),
                "source": {
                    "type": "REST_API",
                    "api_version": "v1",
                    "root_url": f"http://{host}:{port}",
                    "token": kicad_cfg.get("token", ""),
                    "timeout_parts_seconds": 10,
                    "timeout_categories_seconds": 10
                }
            }
            out_path = args.generate_lib.strip() if args.generate_lib.strip() else ""
            if not out_path:
                default_name = lib_name.replace(" ", "_") + ".kicad_httplib"
                out_path = os.path.join(SCRIPT_DIR, default_name)
            else:
                if not out_path.endswith(".kicad_httplib"):
                    out_path = os.path.splitext(out_path)[0] + ".kicad_httplib"
                out_path = os.path.abspath(out_path)
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(lib, f, indent=2)
            logging.info(f"KiCad library file written to '{out_path}'")
            sys.exit(0)
        except Exception as e:
            logging.critical(f"Failed to generate KiCad library file: {e}")
            sys.exit(1)

    # If caching wasn't already forced off via --disable-cache, it's only needed at all
    # when the config actually asks to serve parts and/or categories from it.
    if not DISABLE_CACHE:
        DISABLE_CACHE = not is_cache_needed()

    # Start cache warm-up in a background daemon thread if cache is not disabled
    if not DISABLE_CACHE:
        try:
            client = get_client()
            warmup_thread = threading.Thread(target=client.warm_up_cache, daemon=True)
            warmup_thread.start()
        except Exception as e:
            logging.error(f"Failed to start background cache warm-up thread: {e}")
    else:
        logging.info("Offline caching is disabled. Skipping background cache warm-up.")

    host = CONFIG.get("kicad_server", {}).get("host", "127.0.0.1")
    port = CONFIG.get("kicad_server", {}).get("port", 8010)

    try:
        # ThreadingHTTPServer so KiCad's many requests while populating the tree
        # (one per category, plus cache lookups) can be served concurrently
        # instead of queuing behind a single-threaded handler.
        server = http.server.ThreadingHTTPServer((host, port), KiCadHTTPRequestHandler)
        logging.info(f"Bridge server running on http://{host}:{port}")
        logging.info("Press Ctrl+C to terminate the process.")
        server.serve_forever()
    except KeyboardInterrupt:
        logging.info("Keyboard interrupt received. Shutting down bridge server.")
    except Exception as e:
        logging.critical(f"Server crashed: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
