# volve-databricks-mcp
MCP for Volve field dataset in Databricks

Navigating data in the databricks can be daunting. Even Databricks have Genie but it is slow to navigate files and it does not have native tools to work with geoscience data. Now, you can connect this MCP to your favorite code assistant and you can navigate the Volve data through it. See below how FASTTT⚡it is. 

Ask: *Is there any DLIS file in Volve?*

**This inhouse MCP is 18.9x faster⚡ than Genie**



https://github.com/user-attachments/assets/0f8f8077-c32d-4a38-856d-42da237dbaf0



You need to have access to Databricks Volve in the first place, create an API token, then you can use this MCP. It works with any MCP client (Claude Code, GitHub Copilot in VS Code, Claude Desktop).

> Don't worry about me accessing to your data or workflow. I don't own the API key, you just need to create Databricks API key that serve this Volve dataset. This means information never goes through me. Only between you and Volve Databricks. ☺️

## Ask anything

- **answer "where is X?" and "what do I need for Y?"** from a curated, verified catalog of the
  dataset (reservoir models, well reports, tops, trajectories, PVT, seismic, production, ...),
  including step-by-step data plans for workflows such as building a reservoir model from scratch;
- **summarise a well** in one call: logs by category, trajectories, daily drilling reports,
  WITSML, formation tops, perforations and production totals;
- **browse and search** the ~1.6 TB, ~400k-file volume;
- **open the files**: LAS, DLIS/LIS, SEG-Y, CSV/Excel, PDF/Word/PowerPoint, text/XML, ZIP.
  SEG-Y is read with HTTP range requests, so a 1.3 GB cube can be inspected (headers, extent,
  any trace by inline/crossline) by fetching a few KB to MB.

## Example: Visualizing static model from GRDECL file while Volve stays online



https://github.com/user-attachments/assets/10f0adfb-6e20-4850-8d17-d7d0e9d20a35



## Example questions

- *Where can I find the reservoir models?* / *Where are the well reports for F-11 A?*
- *If I want to build a reservoir model from scratch (not reuse Volve's), what data do I need?*
- *Summarise well 15/9-F-14: trajectory, Hugin tops, CPI log stats, cumulative production.*
- *What are the inline/crossline ranges of the ST10010 full-angle depth stack? Show the trace at IL 10161 / XL 2300.*
- *Which DLIS channels are in the F-11 A LWD file, and what is the ROP range?*

## Setup

1. Get a Databricks personal access token for the workspace hosting the Volve volume
   (User Settings → Developer → Access tokens).
2. Install and configure:

   ```bash
   git clone https://github.com/yohanesnuwara/volve-databricks-mcp
   cd volve-databricks-mcp
   uv sync
   cp .env.example .env      # then put your token in DATABRICKS_TOKEN
   ```

   `.env` is git-ignored and loaded automatically, so the token never has to go into a client
   config. Alternatively set `DATABRICKS_CONFIG_PROFILE` to a profile from `databricks auth login`.

### Claude Code

```bash
claude mcp add volve --scope user -- uv --directory /path/to/volve-databricks-mcp run volve-databricks-mcp
```

Check with `/mcp` in Claude Code. The prompts appear as slash commands, e.g.
`/mcp__volve__plan_reservoir_model`.

### GitHub Copilot (VS Code)

Add to `.vscode/mcp.json` in your workspace (or the user-level MCP config), then use Copilot
Chat in Agent mode:

```json
{
  "servers": {
    "volve": {
      "type": "stdio",
      "command": "uv",
      "args": ["--directory", "/path/to/volve-databricks-mcp", "run", "volve-databricks-mcp"]
    }
  }
}
```

### Claude Desktop and other clients

```json
{
  "mcpServers": {
    "volve": {
      "command": "uv",
      "args": ["--directory", "/path/to/volve-databricks-mcp", "run", "volve-databricks-mcp"]
    }
  }
}
```

The server also runs over HTTP for remote clients:
`uv run volve-databricks-mcp --transport streamable-http --port 8000`.

## Tools

| Tool | What it does |
|---|---|
| `dataset_guide` | Where a kind of data lives (curated catalog), or a full overview of the dataset |
| `data_for_workflow` | Data needed for a workflow (reservoir model, petrophysics, seismic interpretation, production analysis, drilling, 4D) and where each input is |
| `well_overview` | Everything available for one well, with paths, tops, perforations and production totals |
| `list_directory` | Folder contents, optionally recursive |
| `find_files` | Search by name glob, path text or extension (whole volume or one folder) |
| `summarize_folder` | File counts and sizes per subfolder and extension |
| `file_info` | Size, date, detected format (also by content) and the reader to use |
| `open_file` | Open any file with the matching reader |
| `read_las` | LAS header, curves with units and statistics, sample rows, depth range and curve selection |
| `read_dlis` | DLIS/LIS origins, frames, channels, parameters; channel data and statistics for a frame |
| `segy_info` | SEG-Y textual/binary headers, trace count, sampling, survey extent |
| `read_segy_traces` | SEG-Y traces by index or inline/crossline (amplitude statistics and samples) |
| `read_table` | CSV/TSV/Excel: sheets, column types, summaries, filtered and paged rows |
| `read_document` | Text from PDF (page ranges), DOCX, PPTX |
| `read_text` / `grep_file` | Lines or regex matches from text, XML (WITSML), Eclipse decks, ASCII logs |
| `list_archive` | ZIP members, reading only the archive's directory |
| `download_file` | Local copy of a file (cached) for analysis with your own code |

Prompts: `find_volve_data(topic)`, `plan_reservoir_model(focus)`, `summarize_well(well)`.

## How it works and what to expect

- **Latency**: every request to the Databricks Files API takes about 1-3 s, so tools fetch
  only what they need and run requests in parallel. Typical calls take 3-20 s.
- **Caching**: whole-file reads (LAS, DLIS, Excel, PDF...) are downloaded once to
  `~/.cache/volve-databricks-mcp` and reused while the remote file is unchanged; parsed
  spreadsheets and opened SEG-Y headers are kept in memory for the session.
- **Search index**: `find_files` over the whole volume needs a listing of every folder. It is
  built in the background on first use (about 6 minutes) and cached for a week
  (`VOLVE_INDEX_TTL_HOURS`); results are partial until then, and searches with a `path` are
  always available. `PI System Manager Sleipner` (376k sensor files, 93% of all files) is left
  out by default; search it with `path`, or set `VOLVE_INDEX_EXCLUDE=` (empty) to index it too
  (then the first build takes ~17 minutes).
- **Size limits**: readers that need the whole file refuse files above `VOLVE_MAX_DOWNLOAD_MB`
  (default 1024) unless you pass `max_download_mb`.
- **Not parsed**: CGM plots, TIF scans, PDS print files, legacy `.doc`, RMS project internals and
  Eclipse binary results; `file_info` says so and `download_file` gets them for specialised tools.

See `.env.example` for all settings.

## Development

```bash
uv run pytest                 # offline tests; the catalog test also checks paths live if a token is set
```

Code layout: `storage.py` (Databricks access, range reads, cache, index), `formats/` (one module
per file type), `catalog.py` (curated dataset knowledge and workflows), `wells.py` (well-name
matching, tops, perforations, production), `server.py` (MCP tools and prompts).

## Data licence

The Volve data is published by Equinor and the Volve licence partners under their own terms
(`HRS and Terms and conditions for license to data - Volve.pdf` in the volume): you must credit
Equinor and the Volve partners, and may not sell the data. This repository's code is GPL-3.0.
