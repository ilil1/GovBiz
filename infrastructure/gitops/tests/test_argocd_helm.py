"""Render the EKS and kind Helm releases without cluster access and check its dashboard boundary."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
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

    def test_controller_and_dashboard_cluster_permissions(self):
        for environment, rows in (("eks", self.rows), ("local", objects(render("local")["manifest"]))):
            grants = permissions(rows)
            controller = grants["ClusterRole/argocd-application-controller"]
            dashboard = grants["ClusterRole/argocd-server"]
            for role, rules in (("controller", controller), ("dashboard", dashboard)):
                with self.subTest(environment=environment, role=role):
                    for group, resource, verb, _ in rules:
                        self.assertNotIn("*", (group, resource, verb))
                        self.assertNotIn(resource, ("secrets", "pods/exec", "pods/attach"))
                        self.assertNotIn(verb, ("bind", "escalate", "impersonate"))
            self.assertTrue(all(v in ("get", "list", "watch") for _, _, v, _ in dashboard))
            self.assertIn(("", "pods/log", "get", []), dashboard)
            self.assertIn(("apps", "deployments", "patch", []), controller)
            self.assertIn(("batch", "jobs", "create", []), controller)
            self.assertIn(("networking.k8s.io", "networkpolicies", "patch", []), controller)
            config = rows["ConfigMap", "argocd-cm"]["data"]
            self.assertEqual(config["resource.respectRBAC"], "normal")
            self.assertEqual(yaml.safe_load(config["resource.exclusions"]), [
                {"apiGroups": [""], "kinds": ["Secret"], "clusters": ["https://kubernetes.default.svc"]}])
            if environment == "local":
                self.assertFalse(any(group in ("rbac.authorization.k8s.io", "apiextensions.k8s.io")
                                     for group, _, _, _ in controller))
            else:
                self.assertIn(("argoproj.io", "rollouts", "patch", []), controller)
                self.assertIn(("autoscaling", "horizontalpodautoscalers", "patch", []), controller)

    def test_eks_controller_can_delegate_only_permissions_it_holds(self):
        # Kubernetes checks every permission when applying a Role or RoleBinding.
        charts = argocd.ARGO_CHART.parent
        rollouts = charts / "argo-rollouts"
        version = yaml.safe_load((rollouts / "chart.lock.yaml").read_text())["version"]
        resources = objects(subprocess.check_output([
            "helm", "template", "argo-rollouts", rollouts / f"argo-rollouts-{version}.tgz",
            "-n", "govbiz-gitops", "-f", rollouts / "eks/values.yaml",
        ]))
        managed = list(resources.values())
        for source in (charts / "cluster-autoscaler/eks/rbac.yaml", charts / "prometheus/eks/rbac.yaml",
                       bootstrap.ARGO / "release-rbac/release-rbac.yaml"):
            managed.extend(yaml.safe_load_all(source.read_text()))
        grants = permissions(self.rows)
        controller = grants["ClusterRole/argocd-application-controller"]
        for role in managed:
            if not role or role["kind"] not in ("Role", "ClusterRole", "RoleBinding", "ClusterRoleBinding"):
                continue
            name = role["metadata"]["name"]
            resource = role["kind"].lower() + "s"
            self.assertIn(("rbac.authorization.k8s.io", resource, "create", []), controller)
            self.assertTrue(any(g == "rbac.authorization.k8s.io" and r == resource and v == "patch" and name in names
                                for g, r, v, names in controller), (name, resource))
            if role["kind"].endswith("Binding"):
                continue
            allowed = controller
            if role["metadata"].get("namespace") == "govbiz-gitops":
                allowed = allowed + grants["Role/argocd-application-controller"]
            rules, = permissions({(role["kind"], name): role}).values()
            for group, resource, verb, names in rules:
                self.assertTrue(any((g, r, v) == (group, resource, verb)
                                    and (not limits or names and set(names) <= set(limits))
                                    for g, r, v, limits in allowed),
                                (name, group, resource, verb, names))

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
        # Include the GovBiz EKS controller policy and preserve all other grants and bindings.
        self.assertEqual(fingerprint(permissions(self.core)), "ba4577958e1aebd8da0fcfa08a4e70c7b58e2df26a0291d5c893dee6d5e5ecad")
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
        # The dashboard keeps its namespace Role and has read-only cluster access.
        self.assertEqual(fingerprint(permissions(self.dashboard)),
                         "8184adcc2e32b8351af459fcd0fc3b53b4f55ebfd3c0ea304d8fe01bfb4a9ad8")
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
    def test_only_stable_owner_id_is_exported_to_terraform(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp, "private.json")
            values = bootstrap.template()
            values["external"] = dict.fromkeys(bootstrap.EXTERNAL, "private-fixture")
            values["external"]["ADMIN_EMAIL"] = "admin@example.org"
            for content in (values, dict(reversed(list(values.items())))):
                config.write_text(json.dumps(content, indent=2))
                config.chmod(0o600)
                run = subprocess.run([sys.executable, "-B", bootstrap.__file__, str(config), "--installation-id"],
                                     capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertEqual(run.stdout.strip(), fingerprint(values)[:32])
                self.assertEqual(run.stderr, "")

    def test_eks_registration_only_reads_terraform_resources_and_waits_for_readiness(self):
        service = {"metadata": {"labels": {"govbiz.io/bootstrap": "ours"},
                                "annotations": {"meta.helm.sh/release-name": "argocd",
                                                "meta.helm.sh/release-namespace": "govbiz-gitops"}}}
        with patch.object(bootstrap, "kube", side_effect=["uid:ours", json.dumps(service), "", "", "", ""]) as kube:
            bootstrap.check_argocd("ours")
        self.assertEqual([c.args[0] if c.args[0] != "-n" else c.args[2] for c in kube.call_args_list],
                         ["get", "get", "wait", "rollout", "rollout", "rollout"])
        self.assertIn("namespace/govbiz-gitops", kube.call_args_list[0].args)
        self.assertIn("service/argocd-server", kube.call_args_list[1].args)
        self.assertEqual({a for a in kube.call_args_list[2].args if a.startswith("crd/")},
                         {"crd/applications.argoproj.io", "crd/applicationsets.argoproj.io",
                          "crd/appprojects.argoproj.io"})
        self.assertEqual({c.args[4] for c in kube.call_args_list[3:]},
                         {"statefulset/argocd-application-controller", "deployment/argocd-repo-server",
                          "deployment/argocd-server"})

    def test_missing_or_foreign_terraform_install_stops_before_writes(self):
        for namespace, owner, release, target in [
            ("", "ours", "argocd", "govbiz-gitops"),
            ("uid:foreign", "ours", "argocd", "govbiz-gitops"),
            ("uid:ours", "foreign", "argocd", "govbiz-gitops"),
            ("uid:ours", "ours", "other", "govbiz-gitops"),
            ("uid:ours", "ours", "argocd", "other"),
        ]:
            service = {"metadata": {"labels": {"govbiz.io/bootstrap": owner},
                                    "annotations": {"meta.helm.sh/release-name": release,
                                                    "meta.helm.sh/release-namespace": target}}}
            with (self.subTest(namespace=namespace, owner=owner, release=release, target=target),
                  patch.object(bootstrap, "kube", side_effect=[namespace, json.dumps(service)]),
                  self.assertRaises(ValueError)):
                bootstrap.check_argocd("ours")
