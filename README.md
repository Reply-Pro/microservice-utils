# microservice-utils

Utilities and adapters for speeding up microservice development.

## Optional Dependencies (Extras)

The package offers optional functionality through extras. Extras can be installed with the package using the following syntax:

```bash
pip install microservice-utils[gcp_pubsub]
```

**Available extras:**

- **events**: Support for event-driven architectures using pydantic for data validation and parsing.
- **gcp_cloud_run**: Support for Google Cloud Run with the google-cloud-run client library.
- **gcp_cloud_tasks**: Support for Google Cloud Tasks with the google-cloud-tasks client library.
- **gcp_pubsub**: Support for Google Cloud Pub/Sub using the google-cloud-pubsub client library and tenacity for retries.
- **gcp_storage**: Use GCP Cloud Storage with the async gcloud-aio-storage library.
- **novu**: Support for the open-source [novu](https://novu.co) notification center. Can send everything to Reply Pro's notification engine instead of Novu (`docs/novu/adapters.md`).
- **openai**: Support for completions with the OpenAI API.
- **pinecone**: Support for semantic search with Pinecone. The adapter embeds documents with
  sentence-transformers, so this extra installs it too, and with it PyTorch — expect a large download.
- **telnyx**: Support for the Telnyx messaging API.

To install multiple extras, separate them with commas:

```bash
pip install microservice-utils[events,gcp_cloud_run,gcp_cloud_tasks,gcp_pubsub,openai,pinecone]
```

## Checks

The checks run with [nox](https://nox.thea.codes), the same way locally and in CI:

```bash
nox              # format, lint and test
nox -e check_base check_extras
nox -e check_extras_heavy
```

CI runs every session with `--default-venv-backend uv`, so the environments install with
[uv](https://docs.astral.sh/uv/) instead of pip. With uv installed, add the same flag locally
for much faster installs.

`nox -e test` runs pytest on Python 3.11 and 3.14. The tests use several extras together.
They do not import the Pinecone adapter, so the two test environments skip Pinecone,
sentence-transformers and PyTorch. Use `nox -e dev` for a development environment that
includes those packages.

Installing several extras together can hide a missing dependency. `check_base` imports
the core modules with only the base requirements installed. `check_extras` installs each
lightweight extra in isolation and imports its modules. `check_extras_heavy` does the
same for Pinecone, including the embedding stack. The mapping lives in `noxfile.py`.
Adding an extra to `setup.py` without listing it there fails the check.

## GCP Pub/Sub
You can subscribe to multiple subscriptions by subsequently calling `subscribe()`. `wait_for_shutdown` will block IO
for all the subscriptions and wait for the app to be signaled to shut down.

```python
from microservice_utils.google_cloud.adapters.pubsub import Subscriber

subscriber = Subscriber("your-gcp-project-id", prepend_value="staging")

with subscriber:
    subscriber.subscribe(
        "accounts__users", sample_handler
    )

    try:
        subscriber.wait_for_shutdown()
    except KeyboardInterrupt:
        # Gracefully shut down in response to Ctrl+C (or other events)
        subscriber.shutdown()
```

## Releasing a new version
- Update the package version using semver rules (`microservice-utils/__init__.py`)
- Commit and push change
- Create a new tag with the version (e.g. `git tag -a vx.x.x -m ''`)
- `git push --tags` to push the new tag and start the release workflow

## Todos

- [x] Events
- [x] GCP Pub/Sub
- [x] GCP Cloud Tasks
- [ ] JWT validation utils
- [x] Logging
