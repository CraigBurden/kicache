# KiCad 10 InvenTree HTTP Library Bridge

A lightweight, dependency-free local REST API bridge that maps your **InvenTree** parts database directly into the format expected by **KiCad 8.0 / 10**'s HTTP library interface.

This bridge enables electrical engineers to browse, search, and place components from InvenTree directly within the KiCad Symbol Chooser, complete with custom fields, datasheet links, and reference designators.

---

## Key Features

* **High-Performance Transparent Offline Caching**:
  * Persists InvenTree API responses locally in a thread-safe SQLite database (`.inventree_cache.db`).
  * Features a **background pre-fetch warmup thread** at startup to cache all active parts, categories, and parameters, ensuring that parts never placed before are instantly available offline.
  * Dynamically detects network outages or remote server timeouts (`3` seconds), printing warnings and serving cached JSON responses transparently so that the KiCad UI never freezes.
  * Can be dynamically disabled via the command line or config file for direct live testing.
* **Granular Category Nesting Depth**:
  * Fully configurable hierarchy range using `category_min_depth` and `category_max_depth`:
    * To support a single flat consolidated library containing all parts, set either limit to `-1`.
    * To show only the deepest category and none of its parents, set `category_min_depth` and `category_max_depth` to the same level (e.g. `2`).
    * You can configure arbitrary min/max limits (e.g., min of `1` and max of `3`) to restrict visible folders to that range.
  * In all modes, category responses recursively cascade to return all descendants' parts safely.
* **Generic Case-Insensitive Field Renaming**:
  * A powerful `field_renaming` map lets you bind InvenTree properties to custom KiCad symbol fields.
  * Easily maps `IPN` to standard `SKU` fields (or any other custom name).
  * Cleans up parameter lists to prevent duplicate fields in KiCad symbols.
* **Parameter Filtering**:
  * Case-insensitive `parameter_whitelist` and `parameter_blacklist` rules allow you to precisely filter which InvenTree parameters are exposed to KiCad.

---

## Getting Started

### 1. Initialize Configuration
To set up a default config file, run the script with the `--init` command:
```bash
python3 kicache.py --init
```
This generates a template `config.json` inside your working directory without starting the server.

### 2. Configure Credentials
Edit the generated `config.json` file to match your InvenTree server address and API token:
```json
{
  "inventree": {
    "url": "http://your-inventree-server-url/",
    "token": "your-inventree-api-token-here"
  }
}
```

### 3. Run the Server
Launch the local bridge server:
```bash
python3 kicache.py
```
By default, the server runs on `http://127.0.0.1:8010`.

### 4. Link KiCad
1. Open **KiCad 10** (or 8.0+).
2. Navigate to **Preferences > Manage Symbol Libraries...**.
3. Under the **Global Libraries** tab, add a new library.
4. Set the **Library Path** to the absolute path of `inventree_library.kicad_httplib` (which points to the bridge's local endpoint).
5. Open a schematic, press `a` to add a symbol, and browse your InvenTree categories dynamically!

---

## Command Line Interface (CLI) Reference

The script supports the following optional command-line arguments:

| Argument | Short | Default | Description |
| :--- | :--- | :--- | :--- |
| `--config` | `-c` | `config.json` | Path to the JSON configuration file to load or initialize. |
| `--cache` | `-db` | `.inventree_cache.db` | Path to the SQLite cache database file. |
| `--disable-cache`| `-d` | `False` | Completely disables SQLite local offline caching and warm-ups. |
| `--init` | | `False` | Generates a default `config.json` from the embedded template and exits. |

---

## Configuration Reference (`config.json`)

Here is an explanation of all available options in `config.json`:

### 1. `inventree` Section
* **`url`** *(string)*: The root HTTP/HTTPS URL of your remote InvenTree server.
* **`token`** *(string)*: Your InvenTree personal user API token.
* **`api_delay_seconds`** *(float, default: `0.05`)*: Rate limiting delay in seconds applied before making any network request to the InvenTree API to prevent overloading the server.

### 2. `kicad_server` Section
* **`host`** *(string, default: `"127.0.0.1"`)*: The local address the bridge binds to.
* **`port`** *(integer, default: `8010`)*: The local port the bridge listens on.
* **`token`** *(string, optional)*: Local authorization token to secure your bridge.
* **`library_name`** *(string)*: The name of the symbol library displayed in KiCad.
* **`library_description`** *(string)*: A description of the library.
* **`cascade_parts`** *(boolean, default: `false`)*: Whether parts are recursively loaded from all nested subcategories.
* **`category_min_depth`** *(integer/null)*: The minimum depth of InvenTree categories to expose. Set to `-1` for flat mode, `0` or `null` for no lower bound.
* **`category_max_depth`** *(integer/null)*: The maximum depth of InvenTree categories to expose. Set to `-1` for flat mode, `0` for top-level only, `null` for no upper bound.
* **`serve_parts_from_cache`** *(boolean, default: `false`)*: When `true`, part list/detail requests are served instantly from the local offline cache instead of querying InvenTree live.
* **`serve_categories_from_cache`** *(boolean, default: `false`)*: Same as `serve_parts_from_cache`, but for the category list. **If both this and `serve_parts_from_cache` are `false`, the local cache is not used at all**—there's nothing left for it to serve, so it's equivalent to disabling caching entirely.
* **`poll_interval_seconds`** *(integer, default: `60`)*: The polling sync interval in seconds. The background sync thread polls InvenTree using an intelligent `updated_after` filter to refresh only updated parts. Set to `<= 0` to disable. Only relevant when the cache is in use (see above).

### 3. `mappings` Section
* **`symbol_parameter`** *(string, default: `"Symbol"`)*: The parameter name in InvenTree holding the KiCad symbol reference (e.g. `Device:R_Generic`).
* **`footprint_parameter`** *(string, default: `"Footprint"`)*: The parameter name holding the footprint reference.
* **`reference_parameter`** *(string, default: `"Reference"`)*: The parameter name holding the reference designator prefix (e.g. `R`, `C`, `U`).
* **`value_parameter`** *(string or array of strings, default: `"Value"`)*: Parameter name(s) tried in order for the symbol's `Value` field; falls back to the part name if none match.
* **`require_symbol`** *(boolean, default: `false`)*: If set to `true`, the bridge will filter out and completely omit parts from KiCad's library lists that do not have a symbol parameter defined in InvenTree.
* **`field_renaming`** *(object)*: Case-insensitive dynamic dictionary mapping InvenTree parameters to custom KiCad fields. For example, `{"IPN": "SKU"}` automatically populates a visible symbol field `SKU` with the InvenTree IPN.
* **`parameter_whitelist`** *(array of strings)*: If specified, only parameters present in this list are exported to KiCad.
* **`parameter_blacklist`** *(array of strings)*: Parameters in this list are completely excluded from the symbol fields.
* **`skip_blank_parameters`** *(boolean, default: `true`)*: If set to `true`, parameters with no value set in InvenTree are omitted from the KiCad symbol entirely. A parameter's units alone (e.g. `V`, `Ω`) are not treated as a value—without underlying data, the field is skipped rather than exported as a bare unit.

### A note on `config.json` comments
`config.json` (and the template generated by `--init`) may contain `//` and `/* */` comments outside of string values—the loader strips them before parsing. This is JSON-with-comments (JSONC), not strict JSON, so some external tools may reject it if you feed it to them directly.

---

## Verification and Testing

To execute the suite of unit and integration tests (validating API routes, authorization, dynamic configs, and offline fallbacks):
```bash
python3 test_server.py
```
*Note: Make sure to run this command inside the `kicache` folder where `test_server.py` resides.*
