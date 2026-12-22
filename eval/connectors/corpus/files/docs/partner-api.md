# Partner API guide

## Authentication

Send your key in the `X-Harbor-Key` header. Keys are created in the partner portal and can be limited to an address range.

## Creating a shipment

`POST /v3/shipments` accepts one shipment. For more than 100 shipments use the batch endpoint, which answers with a job id.

## Webhooks

We deliver each event at least once. Answer with a 2xx status within 5 seconds; otherwise we try again for up to 24 hours.
