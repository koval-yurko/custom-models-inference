## Always check

- Always check that streaming request handlers release shared locks, such as a GPU lock, on every exit path, including when the client cancels or disconnects mid-stream. <!-- pr-agents-rule:9a290237 -->
