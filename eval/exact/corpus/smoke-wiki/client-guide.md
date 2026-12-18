# Client retry policy

HTTP 429 means the client exceeded the server's request quota. Honor Retry-After or use capped exponential backoff with jitter.
