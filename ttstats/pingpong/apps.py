from django.apps import AppConfig


class PingpongConfig(AppConfig):
    name = 'pingpong'

    def ready(self) -> None:
        import pingpong.signals  # noqa
        import pingpong.flags  # noqa: F401  (registers the system check)
        from pingpong.observability import silence_passkey_success_errors

        silence_passkey_success_errors()
        return super().ready()