from ollama import chat
from pathlib import Path
import json

SYSTEM_PROMPT = Path("auditor_prompt.txt").read_text(encoding="utf-8")

def score_message(message: str, model: str = "gemma4:e4b") -> dict:
    # Replace the [MESSAGE] placeholder with the actual message
    full_prompt = SYSTEM_PROMPT.replace("[MESSAGE]", message)

    response = chat(
        model=model,
        messages=[{"role": "user", "content": full_prompt}],
        format="json",  # forces valid JSON output
        options={
            "temperature": 0.2,   
            "top_p": 0.9,
            "num_ctx": 4096,      
            "num_gpu": 99,        # <-- ADD THIS: Forces all model layers onto the GPU
        },
    )

    return json.loads(response.message.content)


# Test it
test_messages = [
    "Ai economisit 340 MDL în noiembrie plătind cu cardul la Linella. Vezi cum.",
    "Dragă client, îți mulțumim pentru fidelitate! Ai primit cashback.",
    "Felicitări! Ai deblocat un beneficiu special. Intră în aplicație.",
]

for msg in test_messages:
    print(f"\n--- {msg[:60]}...")
    result = score_message(msg)
    print(json.dumps(result, indent=2, ensure_ascii=False))