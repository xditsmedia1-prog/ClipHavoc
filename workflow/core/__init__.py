"""
workflow/core: Shared clean-room engine primitives.
- llm_router: Multi-provider task-based router (Gemini -> Groq/OpenAI -> Ollama)
- fast_ingest: YouTube json3 subtitle parsing, audio energy windows, words-to-avoid filtering
- tts_client: Voiceover generation with Kokoro-FastAPI and dry-run fallback
"""
