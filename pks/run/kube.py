"""Thin wrapper around the official Kubernetes Python client, plus a robust list+watch loop."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path

from kubernetes import client, config, watch
from kubernetes.client.rest import ApiException

log = logging.getLogger(__name__)


class Kube:
    def __init__(self, kubeconfig: Path) -> None:
        self.kubeconfig = kubeconfig
        self._local = threading.local()

    def api(self) -> client.CoreV1Api:
        """One ApiClient per thread (the client's connection pool is not shared safely across threads)."""
        if not hasattr(self._local, "api"):
            cfg = client.Configuration()
            config.load_kube_config(config_file=str(self.kubeconfig), client_configuration=cfg)
            cfg.connection_pool_maxsize = 16
            self._local.api = client.CoreV1Api(client.ApiClient(cfg))
        return self._local.api

    # ---- namespaces ------------------------------------------------------------------------
    def ensure_namespace(self, name: str, labels: dict[str, str] | None = None) -> None:
        body = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": name, "labels": labels or {}}}
        try:
            self.api().create_namespace(body)
        except ApiException as e:
            if e.status != 409:
                raise

    def delete_namespace(self, name: str) -> None:
        try:
            self.api().delete_namespace(name)
        except ApiException as e:
            if e.status != 404:
                raise

    def namespace_exists(self, name: str) -> bool:
        try:
            self.api().read_namespace(name)
            return True
        except ApiException as e:
            if e.status == 404:
                return False
            raise

    # ---- pods / nodes -----------------------------------------------------------------------
    def create_pod(self, namespace: str, manifest: dict) -> None:
        self.api().create_namespaced_pod(namespace, manifest, _request_timeout=30)

    def list_nodes(self) -> list[dict]:
        resp = self.api().list_node(_preload_content=False, _request_timeout=30)
        import json

        return json.loads(resp.data)["items"]


def list_and_watch(
    list_fn: Callable[..., object],
    on_event: Callable[[str, dict], None],
    stop: threading.Event,
    on_relist: Callable[[list[dict]], None] | None = None,
    timeout_s: int = 60,
    **kwargs,
) -> None:
    """List, then watch from that resourceVersion; re-list on 410 Gone or any error, until `stop` is set.

    Objects are delivered as plain dicts (camelCase, as in the API) via on_event(type, obj). After every
    (re-)list, on_relist(items) receives the full current set, so missed events cannot corrupt state.
    """
    import json

    while not stop.is_set():
        try:
            resp = list_fn(_preload_content=False, _request_timeout=30, **kwargs)
            body = json.loads(resp.data)
            rv = body["metadata"]["resourceVersion"]
            items = body["items"]
            if on_relist:
                on_relist(items)
            else:
                for obj in items:
                    on_event("ADDED", obj)
            while not stop.is_set():
                w = watch.Watch()
                for ev in w.stream(
                    list_fn,
                    resource_version=rv,
                    timeout_seconds=timeout_s,
                    allow_watch_bookmarks=True,
                    _preload_content=False,
                    **kwargs,
                ):
                    if stop.is_set():
                        w.stop()
                        break
                    obj = ev["raw_object"]
                    rv = obj.get("metadata", {}).get("resourceVersion", rv)
                    if ev["type"] == "BOOKMARK":
                        continue
                    if ev["type"] == "ERROR":
                        raise ApiException(status=obj.get("code", 500), reason=obj.get("message", ""))
                    on_event(ev["type"], obj)
        except ApiException as e:
            if e.status != 410:
                log.warning("watch error (%s), re-listing", e.status)
            stop.wait(0.5)
        except Exception as e:  # network hiccup etc.: re-list
            log.warning("watch failed (%s: %s), re-listing", type(e).__name__, e)
            stop.wait(1.0)
