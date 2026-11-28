"""Adapt a test double that describes a whole generated app to staged, one-file requests."""


def staged(model):
    def one_file(instruction, data, *args, **kwargs):
        answer = model(instruction, data, *args, **kwargs)
        files = answer.get("files", {}) if isinstance(answer, dict) else {}
        return {"source": files.get(data["target_path"], "")}

    return one_file
