"""Local web workspace: a narrow HTTP API over the one analysis engine (`pipeline.run.analyse`) and saved results.

The server binds to 127.0.0.1, keeps the model key on the server side, never builds a file path from user input and
never sends a model request unless it was started with live mode allowed AND the user confirmed the live run.
"""
