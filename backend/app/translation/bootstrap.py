"""Application composition. Construction never loads persisted user data."""


def build_application(settings, *, factory, dependencies=None):
    return factory(settings=settings, dependencies=dependencies, load=False)
