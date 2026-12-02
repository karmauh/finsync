from finsync.secrets import SecretName


class InMemorySecretStore:
    def __init__(self, initial: dict[SecretName, str] | None = None) -> None:
        self.values: dict[SecretName, str] = dict(initial or {})

    def get(self, name: SecretName) -> str | None:
        return self.values.get(name)

    def set(self, name: SecretName, value: str) -> None:
        self.values[name] = value

    def delete(self, name: SecretName) -> bool:
        return self.values.pop(name, None) is not None


def fixed_token(nbytes: int) -> str:
    return "f" * (nbytes * 2)
