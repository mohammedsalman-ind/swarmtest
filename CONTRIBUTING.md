# Contributing

Use Python 3.10 and Git. Run `python -m pip install '.[study]'`, then `python -m pytest` and `swarmtest demo`. Add small invented fixtures for changes to a gate, retry, ticket state or count. Tests must not contact a model provider.

When reporting a surprising result, include the smallest runnable target and the relevant report rows. Remove private paths, source code and provider keys from logs before sharing. Generated tests are executable Python; review them before keeping them and do not give them access to secrets.
