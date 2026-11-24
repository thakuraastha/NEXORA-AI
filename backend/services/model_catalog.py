"""Hardware-aware choices, with measured performance kept separate from rationale."""

MODEL_GUIDANCE = {
    "qwen2.5-coder:0.5b": {
        "profile": "Tiny / latency baseline",
        "reason": "About 398 MB of code-specialized weights. Useful for short deterministic helpers and measuring the speed/quality tradeoff. Its limited capacity is a poor default for complex apps; independent tests remain mandatory.",
        "source": "https://ollama.com/library/qwen2.5-coder:0.5b",
    },
    "qwen2.5-coder:1.5b": {
        "profile": "Fast / small changes",
        "reason": "Small code-specialized model (~986 MB weights). Useful for short scaffolds and tight memory budgets; review complex logic carefully.",
        "source": "https://ollama.com/library/qwen2.5-coder:1.5b",
    },
    "qwen2.5-coder:3b": {
        "profile": "Balanced",
        "reason": "Code-specialized model (~1.9 GB weights). A practical balance for this 16 GB machine while Kubernetes monitoring and validation also run. This is a hardware-fit recommendation, not a universal quality ranking.",
        "source": "https://ollama.com/library/qwen2.5-coder:3b",
    },
    "qwen2.5-coder:7b": {
        "profile": "Larger coding model",
        "reason": "Larger code-specialized model (~4.7 GB weights). Offers more model capacity for harder code work, with higher CPU inference time and RAM use. Run one model at a time and use observed validation results to judge quality.",
        "source": "https://ollama.com/library/qwen2.5-coder:7b",
    },
    "codellama:latest": {
        "profile": "Legacy baseline",
        "reason": "Retained for comparison with earlier observed runs; not recommended as the default when newer coding choices pass the same checks.",
        "source": "https://ollama.com/library/codellama",
    },
}
