# pei-nwdaf-comms

> Project for PEI evaluation 25/26

## Overview

General communication infrastructure components for the NWDAF (Network Data Analytics Function) system. Provides the shared NATS JetStream consumer package and reverse proxy configuration for inter-service communication within the "Intelligence in Action" platform.

## Technologies

- **NATS JetStream** 2.14 - Persistent messaging between services
- **Python** - Core application language
- **nats-py** 2.11 - Python NATS client
- **AsyncIO** - Python async/await framework for non-blocking operations
- **Nginx** - Alpine-based reverse proxy server
- **Docker** - Containerization
- **pytest** - Testing framework

## Components

### 1. Broker Module (`/broker`, package `aion-broker`)

`subscribe(js, subject, durable, handler)`: the consumer loop every service shares.

- Replicas passing the same `durable` split the messages (each message handled once).
- Handler gets the raw message body (`bytes`); it may be sync or async.
- Handler returns → ack. Handler raises → redelivered after `retry_delay`; dropped after `max_deliver` attempts (poison messages can't loop).
- Publishing needs no helper: `await js.publish(subject, data)`.
- Streams are not created here: they are provisioned by `nats-init` from `Infra/nats/streams/*.json`.

### 2. Nginx Module (`/nginx`)

**API Gateway** - Configured as reverse proxy routing to backend services

**Routes**:
- Dashboard Backend (root `/`)
- ML API (`/api/ml/`)
- Data Ingestion API (`/api/data-ingestion/`)
- Keycloak authentication (planned)
- Policy API (planned)
- Decision API (planned)

**Features**:
- Security headers (XSS protection, frame options, CSP)
- Gzip compression enabled
- Alpine-based lightweight container
- Optimized buffer configurations
- Health check endpoint

## Usage

### Broker

1. Depend on it from a service `pyproject.toml` (editable, so IDEs resolve it):
   ```toml
   [project]
   dependencies = ["aion-broker"]

   [tool.uv.sources]
   aion-broker = { path = "../packages/broker", editable = true }
   ```
   Docker builds get it through an extra build context:
   ```yaml
   build:
     context: .
     additional_contexts:
       broker: ../packages/broker
   ```
   ```dockerfile
   COPY --from=broker . /packages/broker
   ```

2. Consume:
   ```python
   import nats
   from aion_broker import subscribe

   nc = await nats.connect("nats://nats:4222")
   js = nc.jetstream()
   asyncio.create_task(subscribe(js, "aion.raw", durable="my-service", handler=on_message))
   ```

## Testing

Integration tests run against a real NATS server and are skipped when none is reachable:

```bash
docker run -d --rm --name nats-test -p 4222:4222 nats:2.14.10-alpine -js
cd packages/broker && uv run pytest
docker stop nats-test
```

## Development Status

- **Broker component**: done; used by Data-Processor, ML, Decision and Data-Storage
- **Nginx component**: Container ready, awaiting full pipeline implementation for inter-component communication

## TODO

- Define message schemas for communication between components
- Implement full reverse proxy pipeline
- Complete Keycloak integration
