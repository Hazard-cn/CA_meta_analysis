"""Independent table structure and evidence layer built on the archived PaddleOCR results.

The layer never edits the OCR archive. It keeps the OCR cell text and the native PDF
text side by side, records where they disagree, assigns every value a full row and
column path, and leaves design interpretation (arms, strata, statistics meaning) to a
later, explicitly separate step.
"""
VERSION = "0.2.0"
SCHEMA = "table_evidence/0.2"
