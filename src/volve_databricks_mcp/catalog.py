"""Curated knowledge about what is where in the Volve dataset, and what each workflow needs.

Built by surveying the volume (Dec 2026) and its README files. Every path here is checked
against the live volume by tests/test_catalog_online.py, so keep that test passing when editing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

FIELD_FACTS = """\
Volve: oil field in the central North Sea, Norwegian block 15/9 (licence PL046), operated by
Equinor (then Statoil) and produced from the Maersk Inspirer jack-up. Main reservoir: the Hugin
Formation (Middle Jurassic sandstone); key mapped surfaces are Top/Base Hugin, BCU, Ty Fm and
Shetland Gp. Exploration wells 15/9-19 (A, B/BT2, S/SR); development wells 15/9-F-1 ... F-15
with sidetracks. Coordinates: ED50 / UTM zone 31N (from seismic headers and survey files).
Two OBC 3D seismic surveys: ST0202 (2002) and ST10010 (2010), with a 4D co-processing.
IL/XL relation: XL(ST10010) = XL(ST0202); IL(ST10010) = 2 x IL(ST0202) - 1.
Folder names use underscores (15_9-F-11 A); data files use slashes (15/9-F-11 A).
Data licence: see 'HRS and Terms and conditions for license to data - Volve.pdf' at the root
(CC BY 4.0-like; the data may not be sold).
"""


@dataclass(frozen=True)
class Section:
    id: str
    title: str
    description: str
    paths: tuple[tuple[str, str], ...]  # (path relative to volume root, note)
    tags: tuple[str, ...]
    formats: str = ""
    read_with: str = ""
    caveats: str = ""

    def to_dict(self) -> dict:
        d = {
            "id": self.id,
            "title": self.title,
            "description": self.description,
            "locations": [{"path": p, "note": n} if n else {"path": p} for p, n in self.paths],
        }
        for k in ("formats", "read_with", "caveats"):
            if getattr(self, k):
                d[k] = getattr(self, k)
        return d


WLP = "Well_logs_pr_WELL/<wellbore>"  # per-well view of the same well-log data as Well_logs/<category>

SECTIONS: tuple[Section, ...] = (
    # ------------------------------------------------------------------ reservoir models
    Section(
        "eclipse_model",
        "Reservoir simulation model (Eclipse)",
        "Full-field Eclipse 100 black-oil model, history matched to 2016 (VOLVE_2016). Contains the "
        "main deck, corner-point grid, property and region arrays, PVT and relative-permeability "
        "tables, contacts/equilibration, faults, well schedules, and simulation results.",
        (
            ("Reservoir_Model-Eclipse_model/Volve_sim_model_PPA-Eclipse Res Model", "all model files"),
            ("Reservoir_Model-Eclipse_model/Volve_sim_model_PPA-Eclipse Res Model/VOLVE_2016.DATA", "main deck (start here)"),
            ("Reservoir_Model-Eclipse_model/Volve_sim_model_PPA-Eclipse Res Model/GRID_postF1B_Nov2013_locupd_12112013.grdecl", "grid (COORD/ZCORN)"),
            ("Reservoir_Model-Eclipse_model/Volve_sim_model_PPA-Eclipse Res Model/pvt_input_new_combined_PVDG_020610_perch_water_2914m.E100", "PVT tables"),
            ("Reservoir_Model-Eclipse_model/Volve_sim_model_PPA-Eclipse Res Model/SWFN_NEW_PESS_C15_2TABLES.INCL", "water rel-perm (also SGFN_*, SOF3_*)"),
            ("Reservoir_Model-Eclipse_model/Volve_sim_model_PPA-Eclipse Res Model/RSVD_input_new_combined_020610_perch_water_2914m.E100", "Rs vs depth (equilibration)"),
            ("Reservoir_Model-Eclipse_model/Volve_sim_model_PPA-Eclipse Res Model/CONTACT_MAIN-NW-AP2014.GRDECL", "contacts"),
            ("Reservoir_Model-Eclipse_model/Volve_sim_model_PPA-Eclipse Res Model/Volve Sim model and HM per jan-16.pptx", "model & history-match summary slides"),
        ),
        ("reservoir model", "simulation", "eclipse", "dynamic model", "flow simulation", "history match",
         "grid", "pvt", "relative permeability", "relperm", "scal", "schedule", "contacts", "owc", "fipnum",
         "deck", "grdecl"),
        formats="Eclipse ASCII keywords (.DATA, .GRDECL, .INC/.INCL, .SCH, extensionless arrays), binary "
        "results (.UNRST, .UNSMRY, .INIT, .EGRID-style .GRID, .RFT)",
        read_with="read_text / grep_file for ASCII decks (e.g. grep_file pattern '^[A-Z]+' for keywords); "
        "read_document for the .pptx; download_file + resdata/opm for binary results",
    ),
    Section(
        "rms_geomodel",
        "Static geomodels (RMS)",
        "Two Roxar RMS geomodel projects: the 2014 Full Field Geomodel (complete RMS 2012 project tree, "
        "needs RMS to open) and exports from the 2005 PUD/PDO geomodel (fault model, horizon grids, "
        "point surfaces, RESQML, well logs used in the model).",
        (
            ("Reservoir_Model-RMS_model/ReadMe.txt", "description"),
            ("Reservoir_Model-RMS_model/Volve_Full_Field_Geomodel_2014 (pp04xg03gf01sf01.rms2012.0)", "2014 RMS project"),
            ("Reservoir_Model-RMS_model/Export_Data/01-Volve_Production_PUD_PDO_2005", "2005 PUD geomodel exports"),
            ("Reservoir_Model-RMS_model/Export_Data/01-Volve_Production_PUD_PDO_2005/Resque", "RESQML export (vendor-neutral)"),
        ),
        ("reservoir model", "geomodel", "static model", "rms", "facies", "property model", "structural model",
         "fault model", "resqml", "geocellular"),
        formats="RMS project internals (binary, extensionless), RESQML, ASCII surfaces, LAS",
        read_with="list_directory to browse; the RMS project itself needs Roxar RMS. Use the Resque "
        "export or the depth horizons in Geophysical_Interpretations for open tools.",
        caveats="The 2014 project is a deep tree of thousands of small internal files; browse with "
        "list_directory rather than find_files over it.",
    ),
    # ------------------------------------------------------------------ geophysics
    Section(
        "seismic_3d",
        "3D seismic volumes (post-stack)",
        "PSDM stacks from two OBC surveys. ST10010 (2010, processed 2011 'ZC11'): Kirchhoff final "
        "and raw migrations as near/mid/near-mid/far/full angle stacks, each in time (_T) and depth "
        "(_D). ST0202 (2002): 2008 PZ/PS reprocessing ('R08') and 2011 ('ZC11'). 4D-matched "
        "co-processing of both surveys ('ZDC12'). Files are 0.5-1.3 GB each.",
        (
            ("Seismic/README.txt", "naming of processing versions, IL/XL relation"),
            ("Seismic/ST10010/Stacks", "2010 survey stacks (time and depth)"),
            ("Seismic/ST0202/Stacks", "2002 survey stacks"),
            ("Seismic/ST0202vsST10010_4D/Stacks", "4D-matched stacks of both surveys"),
            ("Seismic/2D/ST0299", "2D lines"),
        ),
        ("seismic", "3d seismic", "segy", "stack", "psdm", "amplitude", "angle stack", "avo",
         "interpretation", "4d", "time-lapse", "obc"),
        formats="SEG-Y (IBM float, inline-sorted; inline at byte 189, crossline at 193)",
        read_with="segy_info (headers, extent), read_segy_traces (by inline/crossline); download_file for "
        "full volumes (large)",
    ),
    Section(
        "seismic_prestack",
        "Pre-stack seismic, navigation, acquisition",
        "CIP gathers, pre-migration and raw data, binning/navigation, acquisition QC reports and the "
        "source signature for each survey.",
        (
            ("Seismic/ST10010/Prestack_data", "RMO CIP gathers (time and depth)"),
            ("Seismic/ST10010/Navigation", "binning / navigation"),
            ("Seismic/ST10010/Documentation/Acquisition_report", "acquisition QC report"),
            ("Seismic/ST10010/Other_data/Source_signature", "source wavelet"),
            ("Seismic/ST0202/Prestack_data", "ST0202 gathers"),
        ),
        ("prestack", "gathers", "navigation", "acquisition", "source signature", "wavelet", "avo", "raw seismic"),
        formats="SEG-Y (some with numeric extensions such as .0002680), P1/90 and text navigation",
        read_with="segy_info (detects SEG-Y by content), read_text for navigation/reports",
    ),
    Section(
        "velocity_models",
        "Seismic velocity models",
        "Migration velocity models (TTI 2011, VTI 2008) used for PSDM; useful for depth conversion.",
        (
            ("Seismic/ST10010/Velocities", "2011 TTI model: velocity, delta, epsilon, dip, azimuth"),
            ("Seismic/ST0202/Velocities", "TTI_model_2011, VTI_model_2008"),
        ),
        ("velocity", "depth conversion", "time to depth", "anisotropy", "tti", "vti", "migration velocity"),
        formats="SEG-Y volumes",
        read_with="segy_info / read_segy_traces",
    ),
    Section(
        "horizons",
        "Interpreted horizons (time and depth)",
        "Official interpreted surfaces for BCU, Top/Base Hugin, Ty Fm and Shetland Gp in TWT and in "
        "depth, plus other horizons, multiples and 4D (time-lapse) horizons. Each file has IL, XL, "
        "UTMX, UTMY and TWT or Z. Naming: Surface+Seismic+Interpreter+Domain.dat.",
        (
            ("Geophysical_Interpretations/Horizons/README.txt", "format description"),
            ("Geophysical_Interpretations/Horizons/Horizons_DEPTH/Official_Horizons", "key horizons in depth"),
            ("Geophysical_Interpretations/Horizons/Horizons_TWT/Official_Horizons", "key horizons in time"),
            ("Geophysical_Interpretations/Horizons/Horizons_TWT/Timelapse_Horizons", "4D horizons"),
        ),
        ("horizon", "surface", "structure map", "top hugin", "base hugin", "bcu", "structural framework",
         "interpretation", "depth map", "twt"),
        formats="ASCII columns (.dat)",
        read_with="read_text (first lines), download_file + pandas for gridding",
    ),
    Section(
        "faults",
        "Faults and fault polygons",
        "Official fault sticks (UTMX, UTMY, TWT, stick number, fault name, fixed-width) and fault "
        "polygons at Top and Base Hugin.",
        (
            ("Geophysical_Interpretations/Faults/Volve_Official_Faults.dat", "fault sticks in TWT"),
            ("Geophysical_Interpretations/Faults/README.txt", "column layout"),
            ("Geophysical_Interpretations/Fault_polygons", "Top/Base Hugin fault polygons"),
        ),
        ("fault", "fault sticks", "fault polygon", "structural framework", "structural model", "compartment"),
        formats="fixed-width ASCII",
        read_with="read_text",
        caveats="Fault sticks are in time (TWT): depth-convert them for a depth model.",
    ),
    Section(
        "well_tops",
        "Well picks (formation tops) and perforations",
        "Main formation picks for Volve wells (repeated picks marked Obs# where a well crosses a "
        "formation more than once) and perforation intervals per well.",
        (
            ("Geophysical_Interpretations/Wells/Well_picks_Volve_v1.dat", "formation tops"),
            ("Geophysical_Interpretations/Wells/Well_perforations_Volve.dat", "perforation intervals"),
        ),
        ("well tops", "picks", "formation tops", "markers", "stratigraphy", "perforations", "completion",
         "well correlation", "zonation"),
        formats="ASCII tables",
        read_with="read_text / grep_file (e.g. pattern 'F-14')",
    ),
    Section(
        "vsp_checkshots",
        "VSP and checkshots",
        "Checkshot and VSP data for time-depth relationships and well ties.",
        (
            ("Well_logs/08.VSP_VELOCITY", "per well: checkshots (TZV_*.ASC/LAS), VSP SEG-Y, reports"),
            ("Seismic/VSP/15_9_F_15A_VSP", "walk-away/zero-offset VSP for F-15 A"),
        ),
        ("vsp", "checkshot", "time depth", "well tie", "synthetic", "velocity", "depth conversion"),
        formats="ASC, LAS, SEG-Y, LTI/TIF (scanned)",
        read_with="read_text / read_las / segy_info",
    ),
    # ------------------------------------------------------------------ wells
    Section(
        "well_trajectories",
        "Well trajectories (deviation surveys)",
        "Definitive (ACTUAL) and planned directional surveys per wellbore: header with surface "
        "location (UTM), datum (Inspirer rotary table 54.9 m), calculation method, then MD/Inc/Azi/"
        "TVD/N/E stations. Also well summary PDFs per well.",
        (
            ("Well_technical_data/WellWellbore", "<well>/<wellbore>/'Volve F_<well>_<wellbore>_..._ACTUAL' (text, no extension)"),
            ("Well_technical_data/WellWellbore/15_9-F-14/15_9-F-14/Volve F_F-14_F-14_F-14_ACTUAL", "example survey"),
            ("Well_technical_data/EDM.XML", "Landmark EDM export with all wells (large XML)"),
        ),
        ("trajectory", "deviation survey", "directional survey", "well path", "wellpath", "md tvd",
         "inclination", "azimuth", "well location", "coordinates"),
        formats="ASCII survey reports (extensionless), PDF, EDM XML",
        read_with="read_text (open_file auto-detects text)",
    ),
    Section(
        "well_logs_raw",
        "Well logs: LWD/MWD and wireline",
        "Raw and edited log data per wellbore (gamma ray, resistivity, density, neutron, sonic, "
        "NMR, drilling mechanics, ...). Naming: WL_RAW_* (raw), WLC_* (composite/edited), with the "
        "curve families in the file name. Plots as PDF/CGM.",
        (
            ("Well_logs/02.LWD_EWL", "by category, then well"),
            (f"{WLP}/02.LWD_EWL", "same data organised by well"),
        ),
        ("well logs", "lwd", "mwd", "wireline", "gamma ray", "resistivity", "density", "neutron", "sonic",
         "log data", "dlis", "las", "curves"),
        formats="DLIS, LAS, ASC; plots as PDF/CGM",
        read_with="read_dlis (frames/channels), read_las",
    ),
    Section(
        "petrophysics",
        "Petrophysical interpretation (CPI)",
        "Computed interpretation per wellbore: effective porosity (PHIF), water saturation (SW), "
        "shale volume (VSH), log permeability (KLOGH), bulk volume water (BVW) and sand/carbonate/"
        "coal flags, with the input logs used.",
        (
            ("Well_logs/05.PETROPHYSICAL INTERPRETATION", "by well"),
            (f"{WLP}/05.PETROPHYSICAL INTERPRETATION", "e.g. WLC_PETRO_COMPUTED_OUTPUT_1.LAS"),
            ("Well_logs/06.LFP", "exploration-well petrophysics (LFP) with reports"),
        ),
        ("petrophysics", "cpi", "porosity", "phif", "water saturation", "sw", "vshale", "vsh", "permeability",
         "klogh", "net to gross", "ntg", "net pay", "property modelling", "lfp"),
        formats="LAS (+ ASC info files), PDF/DOC reports",
        read_with="read_las (e.g. curves ['PHIF','SW','VSH','KLOGH'])",
    ),
    Section(
        "pressure",
        "Formation pressure",
        "Formation pressure tests (MWD/wireline, RFT/MDT): raw station data and computed pressures; "
        "use for gradients, fluid contacts and depletion.",
        (
            ("Well_logs/03.PRESSURE", "by well"),
            (f"{WLP}/03.PRESSURE", "FM_PRESS_COMPUTED_*.LAS, FM_PRESS_RAW_*.LAS"),
        ),
        ("pressure", "formation pressure", "rft", "mdt", "pressure gradient", "fluid contact", "owc",
         "depletion", "initial pressure"),
        formats="LAS, ASC, PDF; scanned TIF/LTI for older wells",
        read_with="read_las",
    ),
    Section(
        "core",
        "Core data",
        "Core descriptions, routine core analysis (spreadsheets), core photos/thin sections, and "
        "core-log depth shifts for the exploration wells.",
        (("Well_logs/09.CORE", "15_9-19 A, BT2, S&SR"),),
        ("core", "core analysis", "rca", "scal", "core porosity", "core permeability", "thin section",
         "core photo", "poro-perm", "permeability calibration"),
        formats="XLS/XLSX, PDF, SPW",
        read_with="read_table, read_document",
    ),
    Section(
        "fluids_lab",
        "Fluid (PVT), well test and special core analysis",
        "Laboratory and test data from the exploration wells: DST PVT analyses (single-phase, "
        "bottom-hole and separator samples), crude oil analyses (TBP distillation, wax), a "
        "recombination/PVT and core-flooding study, a well test report, a relative-permeability "
        "spreadsheet, triaxial rock-mechanics tests; plus a PVT report and MDT pressures for F-4.",
        (
            ("Well_logs/14.DIV. REPORTS/15_9-19 A/15-9-19A_027_DST_2A_PVT_analysis_of_single_phase_sample_Volve.pdf", "PVT, DST 2A"),
            ("Well_logs/14.DIV. REPORTS/15_9-19 A/15-9-19A_030_DST_2A_Recombination_and_PVT_analysis_core_flooding_study_Volve.pdf", "recombination PVT + core flooding"),
            ("Well_logs/14.DIV. REPORTS/15_9-19 S&SR/15-9-19SR_ 002_DST_1_PVT_analysis_bottom_hole_and_separator_samples_Volve.pdf", "PVT, DST 1"),
            ("Well_logs/14.DIV. REPORTS/15_9-19 A/15-9-19A_018_DST_2B,TBP-distillation,wax,hydrocarbon_analysis_of_crude_oil_from_well_Volve.pdf", "crude oil analysis"),
            ("Well_logs/14.DIV. REPORTS/15_9-19 A/Well Test Report_nr-20.pdf", "well test"),
            ("Well_logs/14.DIV. REPORTS/15_9-F-4/PVT_ANALYSIS_REPORT_1.PDF", "PVT, development well F-4"),
            ("Well_logs/14.DIV. REPORTS/15_9-F-4/15_9_F_4_MDT_pressure_run_1B.xls", "MDT pressures"),
            ("Well_logs/09.CORE/15_9-19 S&SR/relperm15919S.xls", "relative permeability (SCAL)"),
            ("Well_logs/09.CORE/15_9-19 A/Rock Mechanical Testing Triaxial tests on sandstone Well 15-9-19 A.pdf", "rock mechanics"),
        ),
        ("pvt", "fluid", "fluid properties", "oil properties", "bubble point", "gor", "viscosity", "dst",
         "well test", "drill stem test", "scal", "relative permeability", "relperm", "core flooding",
         "special core analysis", "rock mechanics", "geomechanics", "crude analysis", "fluid sample"),
        formats="PDF reports (some scanned), XLS",
        read_with="read_document (PDF), read_table (XLS)",
        caveats="Lab data come mainly from exploration wells 15/9-19 A and S/SR (plus F-4); check "
        "which well each result represents before using it field-wide.",
    ),
    Section(
        "image_logs",
        "Image logs and dip analysis",
        "Borehole image logs and dip picks (density image dip plots, dip-picking reports).",
        (
            ("Well_logs/07.IMAGE", "image log data"),
            (f"{WLP}/14.DIV.REPORTS", "dip analysis reports and plots (some zipped)"),
        ),
        ("image log", "dip", "dipmeter", "fractures", "bedding", "structural dip"),
        formats="DLIS, PDF, ZIP",
        read_with="read_dlis, read_document, list_archive",
    ),
    Section(
        "mud_logs",
        "Mud logs and other well data categories",
        "Mud logs (lithology, gas), composite logs, production logs (PLT), integrity logs, "
        "biostratigraphy and geochemistry.",
        (
            ("Well_logs/01.MUD_LOG", "mud logs and mud-logging reports"),
            ("Well_logs/04.COMPOSITE", "composite logs"),
            ("Well_logs/10.PRODUCTION LOGS", "PLT"),
            ("Well_logs/11.INTEGRITY LOGS", "cement/casing integrity"),
            ("Well_logs/12.BIOSTRAT", "biostratigraphy"),
            ("Well_logs/13. GEOCHEM", "geochemistry"),
        ),
        ("mud log", "lithology", "gas", "composite log", "plt", "production log", "integrity", "cement",
         "biostratigraphy", "geochemistry", "toc"),
        formats="DLIS, LAS, ASC, DEX, PDF",
        read_with="read_dlis, read_las, read_document",
    ),
    Section(
        "well_inventory",
        "Well data inventory",
        "Spreadsheet matrix of which data category exists for which wellbore, one sheet per well.",
        (("Well_logs/VOLVE_INVENTORY.xlsx", ""), ("Well_logs_pr_WELL/VOLVE_INVENTORY.xlsx", "same file")),
        ("inventory", "what data", "data availability", "well list", "overview"),
        formats="XLSX",
        read_with="read_table (sheet 'INVENTORY' or a well name)",
    ),
    # ------------------------------------------------------------------ reports
    Section(
        "well_reports",
        "Well reports",
        "Per-well reports: final well reports (FWR_DRILLING_*, FWR_MUD_*, FWR Completion), completion "
        "reports (COMPLETION_REPORT_*.PDF) and completion logs, logging programmes, MWD and "
        "mud-logging reports, dip analyses, LFP and PVT reports; plus daily drilling reports (DDR) "
        "for every wellbore and well summary sheets.",
        (
            ("Well_logs/14.DIV. REPORTS", "per-well reports (completion logs, programmes, dips, ...)"),
            (f"{WLP}/14.DIV.REPORTS", "same, by well"),
            ("Well_technical_data/Daily Drilling report - PDF Version", "DDR per wellbore per day (also HTML and XML versions)"),
            ("Well_technical_data/Daily Drilling Report - XML Version", "machine-readable DDR"),
            ("Well_technical_data/WellWellbore", "'Well Summary <well>.pdf' per well"),
        ),
        ("well report", "report", "completion report", "final well report", "fwr", "daily drilling report", "ddr",
         "drilling report", "logging programme", "well summary", "mwd report"),
        formats="PDF, DOCX/DOC, HTML, XML, ZIP",
        read_with="read_document, read_text (XML/HTML), find_files with the well name",
    ),
    Section(
        "field_reports",
        "Field-level reports",
        "The Volve discovery report and the Plan for Development and Operation (PUD), with field "
        "description, reservoir and fluid properties, development concept; plus the dataset licence.",
        (
            ("Reports/Discovery_report.pdf", "discovery report"),
            ("Reports/Volve PUD .pdf", "plan for development (PUD/PDO)"),
            ("HRS and Terms and conditions for license to data - Volve.pdf", "licence terms"),
        ),
        ("field report", "pud", "pdo", "development plan", "discovery", "field description", "stoiip",
         "reserves", "fluid properties", "license", "licence"),
        formats="PDF (large, partly scanned)",
        read_with="read_document (page by page; grep-like search needs download + local tools)",
    ),
    # ------------------------------------------------------------------ production & drilling
    Section(
        "production",
        "Production and injection data",
        "Daily and monthly production per wellbore: oil, gas, water volumes, water injection, "
        "on-stream hours, choke, wellhead and downhole pressure/temperature.",
        (("Production_data/Volve production data.xlsx", "sheets 'Daily Production Data', 'Monthly Production Data'"),),
        ("production", "injection", "rates", "oil rate", "water cut", "gor", "history matching",
         "decline curve", "dca", "bhp", "allocation", "water injection"),
        formats="XLSX",
        read_with="read_table (filter_column 'NPD_WELL_BORE_NAME', value e.g. '15/9-F-14')",
    ),
    Section(
        "drilling_realtime",
        "Real-time drilling data (WITSML)",
        "WITSML 1.4 real-time logs, trajectories and well info per wellbore (time and depth "
        "indexed: ROP, WOB, torque, flow, pressures...).",
        (
            ("WITSML Realtime drilling data", "folders per wellbore, e.g. 'Norway-NA-15_$47$_9-F-1'"),
            ("WITSML Realtime drilling data/Volve - Real Time drilling data 13.05.2018.zip", "everything zipped (2.7 GB)"),
        ),
        ("witsml", "real-time", "drilling data", "rop", "wob", "torque", "drilling optimisation", "npt",
         "mud logging", "time-based"),
        formats="XML (WITSML), ZIP",
        read_with="find_files under the well folder, read_text / grep_file on XML",
    ),
    Section(
        "drilling_engineering",
        "Drilling engineering data",
        "Landmark EDM export (wells, casing, surveys), StressCheck casing designs, site and slot "
        "summaries.",
        (
            ("Well_technical_data/EDM.XML", "EDM database export"),
            ("Well_technical_data/StressCheck", "casing design files"),
            ("Well_technical_data/Site", "site summary"),
        ),
        ("drilling", "casing", "well design", "edm", "stresscheck", "slots", "template"),
        formats="XML, SCK, PDF",
        read_with="grep_file on the EDM XML, read_document",
    ),
    Section(
        "sensor_data",
        "Facility sensor data (PI)",
        "Process sensor time series from the PI System for several tags, and a note on mapping Volve "
        "data to OSDU.",
        (
            ("PI System Manager Sleipner/sensordata", "per-tag folders"),
            ("PI System Manager Sleipner/volve-to-osdu.pdf", "OSDU mapping note"),
        ),
        ("sensor", "pi system", "time series", "facility", "process data", "osdu"),
        caveats="Very deep folder tree with few files; browse with list_directory.",
    ),
    Section(
        "openworks_archive",
        "Interpretation project archive (OpenWorks)",
        "Backups of the Landmark OpenWorks interpretation project (55 GB), restorable only in "
        "OpenWorks/DecisionSpace.",
        (("GeoScience_OW_Archive", "VOLVE_PUBLIC.bck, *_Seismic.dszip, *_Externalfiles.dszip"),),
        ("openworks", "archive", "landmark", "interpretation project", "backup"),
    ),
)

BY_ID = {s.id: s for s in SECTIONS}


@dataclass(frozen=True)
class Step:
    name: str
    needs: str
    sources: tuple[str, ...]  # section ids
    tips: str = ""


@dataclass(frozen=True)
class Workflow:
    id: str
    title: str
    aliases: tuple[str, ...]
    summary: str
    steps: tuple[Step, ...]
    gaps: str = ""
    benchmark: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict:
        out = {"id": self.id, "title": self.title, "summary": self.summary, "steps": []}
        for i, st in enumerate(self.steps, 1):
            out["steps"].append({
                "step": f"{i}. {st.name}",
                "data_needed": st.needs,
                "where_in_volve": [
                    {"dataset": BY_ID[s].title, "paths": [p for p, _ in BY_ID[s].paths],
                     "read_with": BY_ID[s].read_with}
                    for s in st.sources
                ],
                **({"tips": st.tips} if st.tips else {}),
            })
        if self.gaps:
            out["gaps_and_caveats"] = self.gaps
        if self.benchmark:
            out["compare_against_existing"] = [
                {"dataset": BY_ID[s].title, "paths": [p for p, _ in BY_ID[s].paths[:2]]} for s in self.benchmark
            ]
        return out


WORKFLOWS: tuple[Workflow, ...] = (
    Workflow(
        "reservoir_model",
        "Build a reservoir model from scratch (static geomodel + dynamic simulation)",
        ("reservoir model", "reservoir modelling", "geomodel", "static model", "simulation model",
         "build a model", "from scratch", "full field model", "dynamic model"),
        "Volve already ships an Eclipse model and RMS geomodels; to build your own, assemble the raw "
        "inputs below, then use the existing models only as a benchmark.",
        (
            Step("Structural framework",
                 "Key horizons in depth (Top/Base Hugin, BCU, Ty, Shetland), fault sticks/polygons, and "
                 "seismic to re-interpret or QC; a velocity model or checkshots to put time data in depth.",
                 ("horizons", "faults", "seismic_3d", "velocity_models", "vsp_checkshots"),
                 "Depth horizons are ready to grid; fault sticks are in TWT and must be depth-converted. "
                 "ST10010 depth stacks (_D) are the most recent depth imaging."),
            Step("Wells: positions and zonation",
                 "Deviation surveys for every wellbore, formation tops to tie the surfaces, perforations.",
                 ("well_trajectories", "well_tops")),
            Step("Petrophysics for property modelling",
                 "Porosity, water saturation, shale volume, permeability logs (CPI), plus raw logs if you "
                 "want to redo the interpretation; core data to calibrate porosity/permeability.",
                 ("petrophysics", "well_logs_raw", "core"),
                 "CPI LAS files already contain PHIF, SW, VSH, KLOGH and sand/carbonate/coal flags; "
                 "upscale them to the grid and use the flags for facies."),
            Step("Facies and trends (optional)",
                 "Facies from CPI flags, core descriptions and image logs; seismic attributes (angle stacks) "
                 "as secondary trends.",
                 ("petrophysics", "core", "image_logs", "seismic_3d")),
            Step("Fluids, contacts and initial pressure",
                 "Formation pressure data for gradients and contacts; PVT and SCAL (rel-perm, capillary "
                 "pressure) properties.",
                 ("pressure", "fluids_lab", "field_reports"),
                 "Pressure gradients give fluid contacts. PVT comes from DST samples of 15/9-19 A/SR and "
                 "F-4; SCAL is limited to one rel-perm table (15/9-19 S) and a core-flooding study, so "
                 "compare with the Eclipse SWFN/SOF3/SGFN tables."),
            Step("Dynamic data for history matching",
                 "Production and injection rates and pressures per well, completion/perforation history, "
                 "PLTs.",
                 ("production", "well_tops", "mud_logs", "well_reports"),
                 "Production data is daily per wellbore; perforations are in Well_perforations_Volve.dat "
                 "and completion logs in the well reports."),
        ),
        gaps="Lab data (PVT, SCAL, core) are concentrated in the exploration wells 15/9-19 A/S/SR and "
        "F-4, mostly as PDF reports; SCAL in particular is thin. Older wells' logs are partly scanned "
        "(TIF/LTI). Fault sticks are only in time. Check coverage per well with well_overview.",
        benchmark=("eclipse_model", "rms_geomodel"),
    ),
    Workflow(
        "petrophysical_interpretation",
        "Petrophysical interpretation of a well",
        ("petrophysics", "log interpretation", "cpi", "porosity", "saturation", "formation evaluation"),
        "Interpret raw logs into porosity, saturation, shale volume and permeability.",
        (
            Step("Raw logs", "GR, resistivity, density, neutron, sonic (LWD/wireline)", ("well_logs_raw",)),
            Step("Calibration", "Core porosity/permeability, formation pressure, mud logs, fluid data",
                 ("core", "pressure", "mud_logs", "fluids_lab")),
            Step("Zonation", "Formation tops", ("well_tops",)),
            Step("Compare", "Existing CPI results", ("petrophysics",)),
        ),
    ),
    Workflow(
        "seismic_interpretation",
        "Seismic interpretation and depth conversion",
        ("seismic interpretation", "horizon picking", "depth conversion", "well tie", "mapping", "structural interpretation"),
        "Interpret horizons and faults on the 3D volumes and tie them to wells.",
        (
            Step("Seismic volumes", "Time or depth stacks; angle stacks for AVO", ("seismic_3d",)),
            Step("Well ties", "Checkshots/VSP, sonic and density logs, tops, trajectories, wavelet",
                 ("vsp_checkshots", "well_logs_raw", "well_tops", "well_trajectories", "seismic_prestack")),
            Step("Velocity", "Migration velocity models", ("velocity_models",)),
            Step("Compare", "Official horizons and faults", ("horizons", "faults")),
        ),
    ),
    Workflow(
        "production_analysis",
        "Production analysis, decline curves and history matching",
        ("production analysis", "decline curve", "dca", "history matching", "rate transient", "forecast",
         "water cut", "material balance"),
        "Analyse rates and pressures per well and field.",
        (
            Step("Rates and pressures", "Daily/monthly oil, gas, water, injection, BHP, WHP", ("production",)),
            Step("Completions", "Perforations, completion logs, PLTs", ("well_tops", "well_reports", "mud_logs")),
            Step("Reservoir context", "Fluid properties, well tests, simulation model results",
                 ("fluids_lab", "eclipse_model")),
        ),
    ),
    Workflow(
        "drilling_analysis",
        "Drilling performance analysis",
        ("drilling", "rop", "npt", "drilling optimisation", "drilling performance", "witsml"),
        "Analyse drilling performance from real-time and daily reports.",
        (
            Step("Real-time drilling data", "ROP, WOB, torque, flow, pressures vs time/depth", ("drilling_realtime",)),
            Step("Daily reports", "Activities, NPT, operations", ("well_reports",)),
            Step("Well design", "Trajectories, casing, EDM", ("well_trajectories", "drilling_engineering")),
        ),
    ),
    Workflow(
        "4d_seismic",
        "4D (time-lapse) seismic analysis",
        ("4d", "time-lapse", "timelapse", "monitoring", "saturation change"),
        "Compare the 2002 and 2010 surveys to see production effects.",
        (
            Step("Matched volumes", "4D co-processed stacks of ST0202 and ST10010", ("seismic_3d",)),
            Step("4D horizons", "Time-lapse horizons", ("horizons",)),
            Step("Production context", "Injection/production between surveys", ("production",)),
        ),
    ),
)

WF_BY_ID = {w.id: w for w in WORKFLOWS}

_WORD = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> set[str]:
    return set(_WORD.findall(text.lower()))


def search_sections(query: str, limit: int = 5) -> list[tuple[float, Section]]:
    """Rank catalog sections against a free-text question (tag phrases count most)."""
    q = query.lower()
    qt = _tokens(q)
    scored = []
    for s in SECTIONS:
        score = 0.0
        for tag in s.tags:
            if tag in q:
                score += 3 + len(tag.split())
            elif _tokens(tag) & qt:
                score += 1
        score += 0.5 * len(qt & _tokens(s.title))
        score += 0.2 * len(qt & _tokens(s.description))
        if score > 0:
            scored.append((score, s))
    scored.sort(key=lambda x: -x[0])
    if scored:  # drop weak matches relative to the best one
        top = scored[0][0]
        scored = [x for x in scored if x[0] >= 0.3 * top]
    return scored[:limit]


def match_workflow(query: str) -> Workflow | None:
    q = query.lower().strip()
    if q in WF_BY_ID:
        return WF_BY_ID[q]
    best, best_score = None, 0
    for w in WORKFLOWS:
        score = sum(3 + len(a.split()) for a in w.aliases if a in q)
        score += len(_tokens(q) & _tokens(w.title))
        if score > best_score:
            best, best_score = w, score
    return best if best_score >= 2 else None
