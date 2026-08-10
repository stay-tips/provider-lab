# Provider contract references

This directory contains only protocol and consumer-contract references for provider adapters.
It contains no runtime implementation, synthetic state or test fixtures.

Each `consumed-surface.yaml` records the smallest surface currently consumed by the adjacent
Stay.Tips API. It is the implementation checklist for the corresponding Provider Lab adapter.
Where an official OpenAPI or WSDL is later pinned, store it beside the consumer contract and add
its version, retrieval date and source URL to that provider's `sources` section.

These files are descriptive references until contract tests mark individual operations as
`verified`. Code remains the source of truth for the requests currently emitted by Stay.Tips.

