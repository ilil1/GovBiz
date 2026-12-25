"""Render the EKS and kind Helm releases without cluster access and check its dashboard boundary."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import yaml

from observability_placement import assert_observability_preferred

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eks/scripts"))
import bootstrap
from infrastructure.gitops.scripts.helm import argocd


def objects(data):
    rows = {}
    for row in yaml.load_all(data, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)):
        if not row:
            continue
        key = row["kind"], row["metadata"]["name"]
        if key in rows:
            raise ValueError(f"Duplicate {key}")
        rows[key] = row
    return rows


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def permissions(rows):
    result = {}
    for (kind, name), row in rows.items():
        if kind in ("ClusterRole", "Role"):
            result[kind + "/" + name] = sorted(
                (group, resource, verb, sorted(rule.get("resourceNames", [])))
                for rule in row["rules"] for group in rule.get("apiGroups", ["nonResource"])
                for resource in rule.get("resources", rule.get("nonResourceURLs", [])) for verb in rule["verbs"])
        if kind.endswith("RoleBinding"):
            subjects = []
            for subject in row["subjects"]:
                namespace = subject.get("namespace", row["metadata"].get("namespace"))
                if namespace != "govbiz-gitops":
                    raise ValueError(f"Unexpected binding namespace for {name}: {namespace}")
                # Compare with the original upstream RBAC baseline after checking the new namespace.
                subjects.append({**subject, "namespace": "argocd"})
            result[kind + "/" + name] = [row["roleRef"], subjects]
    return result


def specs(rows, kind):
    return {name: r["spec"] for (k, name), r in rows.items() if k == kind}


def render(environment):
    return json.loads(subprocess.check_output(
        ["helm", "install", *argocd.chart_args(environment), "--server-side=true", "--dry-run=client", "--output", "json"],
        env=argocd.helm_env(),
    ))


class ArgoChartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        release = render("eks")
        cls.namespace = release["namespace"]
        cls.metadata = release["chart"]["metadata"]
        cls.rows = objects(release["manifest"])
        cls.dashboard = {k: v for k, v in cls.rows.items() if k[1] in ("argocd-server", "argocd-server-ingress")}
        cls.core = {k: v for k, v in cls.rows.items() if k not in cls.dashboard}

    def test_shared_namespace(self):
        self.assertEqual(self.namespace, "govbiz-gitops")
        for (kind, name), row in self.rows.items():
            if not kind.startswith("Cluster") and kind != "CustomResourceDefinition":
                self.assertEqual(row["metadata"]["namespace"], self.namespace, (kind, name))

    def test_kind_installs_authenticated_dashboard_without_eks_or_application_resources(self):
        release = render("local")
        self.assertEqual(release["namespace"], "govbiz-gitops")
        rows = objects(release["manifest"])
        self.assertEqual(release["chart"]["metadata"]["version"], self.metadata["version"])
        for kind in ("Deployment", "StatefulSet", "Service"):
            self.assertEqual(set(specs(rows, kind)), set(specs(self.rows, kind)))
        for kind in ("Deployment", "StatefulSet"):
            for name, spec in specs(rows, kind).items():
                pod = spec["template"]["spec"]
                self.assertNotIn("govbiz.io/workload-pool", pod.get("nodeSelector", {}))
                self.assertNotIn("nodeAffinity", pod.get("affinity", {}))
                self.assertFalse(pod.get("hostNetwork"))
                self.assertEqual(pod["containers"][0]["image"],
                                 self.rows[kind, name]["spec"]["template"]["spec"]["containers"][0]["image"])
        self.assertEqual(specs(rows, "CustomResourceDefinition"), specs(self.rows, "CustomResourceDefinition"))
        self.assertTrue(all(row["metadata"]["annotations"]["helm.sh/resource-policy"] == "keep"
                            for (kind, _), row in rows.items() if kind in ("CustomResourceDefinition", "Secret")))
        self.assertFalse({"Application", "AppProject", "Ingress", "HTTPRoute", "PersistentVolumeClaim"}
                         & {kind for kind, _ in rows})
        self.assertEqual(rows["ConfigMap", "argocd-cm"]["data"], self.rows["ConfigMap", "argocd-cm"]["data"])
        self.assertEqual(permissions({k: v for k, v in rows.items() if k[1] == "argocd-server"}),
                         permissions(self.dashboard))
        server = rows["Deployment", "argocd-server"]["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(server["args"], ["/usr/local/bin/argocd-server", "--port=8080", "--metrics-port=8083",
                                          "--insecure=false", "--disable-auth=false"])
        self.assertTrue(all("hostPort" not in port for port in server["ports"]))
        self.assertEqual(specs(rows, "Service")["argocd-server"], specs(self.rows, "Service")["argocd-server"])
        for svc in specs(rows, "Service").values():
            self.assertEqual(svc.get("type", "ClusterIP"), "ClusterIP")
            self.assertFalse(svc.get("externalIPs"))
            self.assertTrue(all("nodePort" not in port for port in svc["ports"]))
        policies = specs(rows, "NetworkPolicy")
        self.assertEqual(set(policies), {"argocd-server-ingress", "argocd-internal"})
        self.assertEqual(policies["argocd-server-ingress"], {
            "podSelector": {"matchLabels": {"app.kubernetes.io/name": "argocd-server"}},
            "policyTypes": ["Ingress"], "ingress": []})
        self.assertNotIn("argocd-server", policies["argocd-internal"]["podSelector"]["matchExpressions"][0]["values"])
        source, = policies["argocd-internal"]["ingress"][0]["from"]
        self.assertEqual(source, {"podSelector": {"matchLabels": {"app.kubernetes.io/instance": "argocd"}}})
        for kind in ("Deployment", "StatefulSet"):
            for spec in specs(rows, kind).values():
                self.assertEqual(spec["template"]["metadata"]["labels"]["app.kubernetes.io/instance"], "argocd")
        hook, = [h for h in release["hooks"] if h["kind"] == "Job"]
        self.assertEqual(hook["name"], "argocd-redis-secret-init")
        self.assertIn("pre-install", hook["events"])

    def test_pinned_core_policies(self):
        lock = yaml.safe_load((argocd.ARGO_CHART / "chart.lock.yaml").read_text())
        self.assertEqual(lock["sha256"], "6eda90bdd18de538511c9b9aca1ca7ba7a1ca5b919f598714d0e91cd7155d119")
        for field in ("name", "appVersion", "version"):
            self.assertEqual(self.metadata[field], lock[field])
        # Baselines from upstream v3.5.3 core-install.yaml, SHA-256 1a87025d…e45c448.
        self.assertEqual(fingerprint(specs(self.rows, "CustomResourceDefinition")), "732e5f2207e226c2c5dbd1b769ad86395e8063badbbb155f3edd4718a4225042")
        self.assertEqual(fingerprint(specs(self.core, "NetworkPolicy")), "b148e3175f54e7b14d26bd34f4b0238b140bc5b78ee303da0d9667df3df41ff9")
        self.assertEqual(fingerprint(permissions(self.core)), "a9bec3789aca23b8bed134fbcb0e3bcf3daef2e6dec5e0f123fb0034d872b21a")
        for (kind, _), row in self.rows.items():
            if kind in ("Secret", "CustomResourceDefinition"):
                self.assertEqual(row["metadata"]["annotations"]["helm.sh/resource-policy"], "keep")

    def test_five_workloads_and_existing_service_endpoints(self):
        workloads = {**specs(self.rows, "StatefulSet"), **specs(self.rows, "Deployment")}
        self.assertEqual(set(workloads), {"argocd-application-controller", "argocd-repo-server",
                                          "argocd-applicationset-controller", "argocd-redis", "argocd-server"})
        self.assertNotIn("Job", {k for k, _ in self.rows})
        pods = {}
        for name, spec in workloads.items():
            self.assertEqual(spec["replicas"], 1)
            pod = spec["template"]["spec"]
            pods[name] = pod
            with self.subTest(workload=name):
                # The official soft preset uses 1. The server overrides the chart affinity.
                assert_observability_preferred(self, pod, weight=100 if name == "argocd-server" else 1)
                anti = pod["affinity"]["podAntiAffinity"]
                self.assertNotIn("requiredDuringSchedulingIgnoredDuringExecution", anti)
                first = anti["preferredDuringSchedulingIgnoredDuringExecution"][0]
                self.assertEqual(first["weight"], 100)
                self.assertEqual(first["podAffinityTerm"]["topologyKey"], "kubernetes.io/hostname")
                self.assertEqual(first["podAffinityTerm"]["labelSelector"]["matchLabels"],
                                 {"app.kubernetes.io/name": name})
            self.assertEqual(spec["template"]["metadata"]["labels"]["app.kubernetes.io/name"], name)
            self.assertEqual(pod["serviceAccountName"], name)
            self.assertEqual(pod["automountServiceAccountToken"], name != "argocd-repo-server")
            container, = pod["containers"]
            image = "public.ecr.aws/docker/library/redis:8.2.3-alpine" if name == "argocd-redis" else "quay.io/argoproj/argocd:v3.5.3"
            self.assertEqual(container["image"], image)
            if name != "argocd-applicationset-controller":
                password, = [e for e in container["env"] if e["name"] == "REDIS_PASSWORD"]
                self.assertEqual(password["valueFrom"]["secretKeyRef"], {"name": "argocd-redis", "key": "auth", "optional": False})
        init, = pods["argocd-redis"]["initContainers"]
        self.assertEqual(init["command"], ["argocd", "admin", "redis-initial-password"])
        self.assertEqual(init["image"], "quay.io/argoproj/argocd:v3.5.3")
        self.assertEqual({n: sorted(p["port"] for p in s["ports"]) for n, s in specs(self.rows, "Service").items()},
                         {"argocd-metrics": [8082], "argocd-applicationset-controller": [7000, 8080],
                          "argocd-repo-server": [8081, 8084], "argocd-redis": [6379], "argocd-server": [8080]})

    def test_integrated_dashboard_rbac(self):
        expected = {(kind, "argocd-server") for kind in (
            "Deployment", "Service", "ServiceAccount", "Role", "RoleBinding", "ClusterRole", "ClusterRoleBinding")}
        self.assertEqual(set(self.dashboard), expected | {("NetworkPolicy", "argocd-server-ingress")})
        for (kind, _), row in self.dashboard.items():
            if not kind.startswith("Cluster"):
                self.assertEqual(row["metadata"]["namespace"], "govbiz-gitops")
        # Normalized rules and bindings of the previously deployed v3.5.3 dashboard.
        self.assertEqual(fingerprint(permissions(self.dashboard)),
                         "192355d0ca06d0fbd128d658fbf8cab1f89e44b4c30ea3cc6398b510a760da15")
        self.assertFalse({"Ingress", "HTTPRoute", "Application", "AppProject"} & {k for k, _ in self.rows})

    def test_dashboard_placement_and_probes(self):
        spec = self.dashboard["Deployment", "argocd-server"]["spec"]
        self.assertEqual(spec["strategy"]["rollingUpdate"], {"maxSurge": 0, "maxUnavailable": 1})
        pod = spec["template"]["spec"]
        self.assertFalse(pod.get("initContainers"))
        terms = pod["affinity"]["podAntiAffinity"]["preferredDuringSchedulingIgnoredDuringExecution"]
        self.assertEqual([item["weight"] for item in terms], [100, 5])
        server, = pod["containers"]
        self.assertEqual(server["imagePullPolicy"], "Always")
        mtls, = [v for v in pod["volumes"] if v["name"] == "argocd-repo-server-mtls"]
        self.assertEqual(mtls["secret"]["secretName"], mtls["name"])
        self.assertTrue(mtls["secret"]["optional"])
        self.assertIn({"mountPath": "/app/config/reposerver/mtls", "name": mtls["name"]}, server["volumeMounts"])
        env = {v["name"]: v for v in server["env"]}
        self.assertEqual(len(server["env"]), len(env))
        for suffix in ("CLIENT_CERT", "CLIENT_CERT_KEY", "CA_CERT"):
            var = env[f"ARGOCD_SERVER_REPO_SERVER_{suffix}_PATH"]
            ref = var["valueFrom"]["configMapKeyRef"]
            self.assertEqual(ref["name"], "argocd-cmd-params-cm")
            self.assertTrue(ref["optional"])
        self.assertEqual(server["resources"]["requests"], {"cpu": "50m", "memory": "128Mi"})
        self.assertEqual(server["resources"]["limits"], {"cpu": "500m", "memory": "384Mi"})
        for key, path, timeout in (("readinessProbe", "/healthz", 1), ("livenessProbe", "/healthz?full=true", 5)):
            probe = server[key]
            self.assertEqual(probe["httpGet"], {"path": path, "port": "server"})
            self.assertEqual((probe["initialDelaySeconds"], probe["periodSeconds"], probe["timeoutSeconds"]),
                             (3, 30, timeout))

    def test_authenticated_gateway_only_dashboard(self):
        self.assertEqual(self.rows["ConfigMap", "argocd-cm"]["data"],
                         yaml.safe_load((bootstrap.ARGO / "argocd-config.yaml").read_text())["data"])
        for name in ("argocd-rbac-cm", "argocd-cmd-params-cm"):
            self.assertFalse(self.rows["ConfigMap", name].get("data"))
        secret = self.rows["Secret", "argocd-secret"]
        self.assertFalse(secret.get("data") or secret.get("stringData"))
        pod = self.dashboard["Deployment", "argocd-server"]["spec"]["template"]["spec"]
        server, = pod["containers"]
        self.assertEqual(server["image"], "quay.io/argoproj/argocd:v3.5.3")
        self.assertFalse(pod.get("hostNetwork"))
        self.assertFalse(any("hostPort" in port for port in server["ports"]))
        self.assertEqual(server["args"], ["/usr/local/bin/argocd-server", "--port=8080", "--metrics-port=8083",
                                          "--insecure=false", "--disable-auth=false", "--rootpath=/argocd"])
        service = self.dashboard["Service", "argocd-server"]["spec"]
        self.assertEqual(service["type"], "ClusterIP")
        self.assertNotIn("externalIPs", service)
        self.assertEqual(service["ports"], [{"name": "https", "port": 8080, "targetPort": 8080, "protocol": "TCP"}])
        policy = self.dashboard["NetworkPolicy", "argocd-server-ingress"]["spec"]
        labels = self.dashboard["Deployment", "argocd-server"]["spec"]["template"]["metadata"]["labels"]
        self.assertTrue(service["selector"].items() <= labels.items())
        self.assertEqual(policy["podSelector"]["matchLabels"], {"app.kubernetes.io/name": "argocd-server"})
        self.assertEqual(policy["policyTypes"], ["Ingress"])
        self.assertNotIn("egress", policy)
        self.assertEqual(policy["ingress"], [{"from": [{
            "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "govbiz-msa"}},
            "podSelector": {"matchLabels": {"app.kubernetes.io/name": "api-gateway"}},
        }], "ports": [{"protocol": "TCP", "port": 8080}]}])


class ArgoInstallationTests(unittest.TestCase):
    def test_failed_helm_install_stops_before_registration(self):
        failure = subprocess.CalledProcessError(1, ["helm", "upgrade"])
        with (patch.object(bootstrap, "create_once"),
              patch.object(bootstrap, "command", side_effect=[bootstrap.HELM_VERSION, "", failure]),
              patch.object(bootstrap, "kube") as kube,
              patch.object(bootstrap, "sync_foundation") as register,
              self.assertRaises(subprocess.CalledProcessError)):
            bootstrap.install({}, "ours", "sha", "account")
        kube.assert_not_called()
        register.assert_not_called()

    def test_new_release_and_owned_retry(self):
        for lookup in ([""], ["argocd", "argocd"]):
            with (self.subTest(lookup=lookup), patch.object(bootstrap, "create_once") as create,
                  patch.object(bootstrap, "command", side_effect=[bootstrap.HELM_VERSION, *lookup, ""]) as command,
                  patch.object(bootstrap, "kube") as kube,
                  patch.dict(os.environ, {"HELM_KUBECONTEXT": "local", "KUBECONFIG": "eks-only"})):
                bootstrap.install_argocd("ours")
                create.assert_called_once()
                args = command.call_args.args
                self.assertEqual(args[:4], ("helm", "upgrade", "--install", "argocd"))
                self.assertIn("govbiz.io/bootstrap=ours", args)
                self.assertIn("--wait", args)
                self.assertNotIn("--take-ownership", args)
                env = command.call_args.kwargs["env"]
                self.assertNotIn("HELM_KUBECONTEXT", env)
                self.assertEqual(env["KUBECONFIG"], "eks-only")
                self.assertIn("crd/applicationsets.argoproj.io", kube.call_args_list[0].args)
                self.assertEqual(kube.call_count, 4)
                self.assertIn("deployment/argocd-server", kube.call_args.args)

    def test_other_release_or_invalid_helm_blocks_registration(self):
        for values in (["v3.18.0"], [bootstrap.HELM_VERSION, "argocd", ""]):
            with (self.subTest(values=values), patch.object(bootstrap, "create_once"),
                  patch.object(bootstrap, "command", side_effect=values) as command,
                  patch.object(bootstrap, "sync_foundation") as register, self.assertRaises(ValueError)):
                bootstrap.install({}, "ours", "sha", "account")
            register.assert_not_called()
            self.assertNotIn("upgrade", str(command.call_args_list))
