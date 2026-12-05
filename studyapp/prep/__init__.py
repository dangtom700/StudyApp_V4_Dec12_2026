"""Preparing new PDFs before ingest (the V2/V3 front of the pipeline):

    dedupe  ->  compress  ->  hash (rename to <sha256>.pdf)  ->  ingest

New downloads are dropped into articles/ or books/ under their download
names; anything not yet named <sha256>.pdf is "incoming".
"""
