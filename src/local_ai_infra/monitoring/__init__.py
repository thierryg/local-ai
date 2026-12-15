"""Live metrics and the monitoring stack (decision D-04).

* :mod:`.collectors`, :mod:`.procfs`, :mod:`.gpu`: live resource sampling for the CLI.
* :mod:`.probe`, :mod:`.prometheus`, :mod:`.normalize`: AI metrics (synthetic streaming
  probes, Prometheus text format, runtime metric normalization).
* :mod:`.agent`: the ``local-ai monitoring agent`` Prometheus endpoint.
* :mod:`.stack`: plan / install / verify of Prometheus, Alertmanager, exporters, Loki,
  Alloy and Grafana.

Static hardware inventory lives in :mod:`local_ai_infra.hardware`, not here.
"""
