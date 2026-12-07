"""Hybrid Assist 2.0: a provider-neutral model delegation layer for Claude Code.

Claude Code stays the primary agent. Hybrid Assist discovers local Ollama models,
routes a delegated task to a suitable model, escalates to a hosted provider only
when the workspace policy allows it, validates the output and returns it to
Claude as an untrusted proposal. Delegated models never write files or run
commands.
"""

__version__ = "2.5.0"
__author__ = "Jeethendra Kumar"
__url__ = "https://github.com/jeethk/hybrid-assist"
CONTRACT_VERSION = "2.0"
