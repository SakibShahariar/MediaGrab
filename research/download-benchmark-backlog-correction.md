# Benchmark fixture backlog correction

The first two benchmark runs used Python's standard `ThreadingHTTPServer`, whose default listen backlog is only five pending connections. That is too small for the 16-worker test case and can measure the fixture's accept queue rather than the downloader.

The benchmark server now sets `request_queue_size = 128` before binding/listening. This does not change the production downloader; it removes a test-fixture bottleneck. The same 16 MiB / 3-run matrix will be repeated with the current two-ranges-per-worker scheduler.

Do not treat the previous 16-connection numbers as a reliable estimate until this corrected run is complete.
