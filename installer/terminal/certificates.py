"""Let's Encrypt DNS-01 for the terminal installer."""

import datetime as dt
from pathlib import Path

from acme import client, errors, messages
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
import dns.resolver
import josepy


DIRECTORY = "https://acme-v02.api.letsencrypt.org/directory"


class NewCertificateRequestRequired(ValueError):
    """The failed DNS challenge requires a fresh ACME order."""


def private_key(path):
    if not path.exists():
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                          serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return serialization.load_pem_private_key(path.read_bytes(), password=None)


class CertificateOrder:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.account_path = self.folder / "account.json"
        self.order_path = self.folder / "order.json"
        self.key_path = self.folder / "privkey.pem"
        self.chain_path = self.folder / "fullchain.pem"
        self.key = josepy.JWKRSA(key=private_key(self.folder / "account.pem"))

    def acme_client(self, register=False):
        account = messages.RegistrationResource.json_loads(self.account_path.read_text()) if self.account_path.exists() else None
        network = client.ClientNetwork(self.key, account=account, timeout=25)
        acme = client.ClientV2(client.ClientV2.get_directory(DIRECTORY, network), network)
        if account is None:
            if not register:
                raise ValueError("Start a certificate request first.")
            try:
                account = acme.new_account(messages.NewRegistration.from_data(terms_of_service_agreed=True))
            except errors.ConflictError as error:
                account = acme.query_registration(messages.RegistrationResource(uri=error.location, body=messages.Registration()))
            self.account_path.write_text(account.json_dumps())
        return acme

    @staticmethod
    def dns_challenge(order):
        for authorization in order.authorizations:
            if authorization.body.status == messages.STATUS_VALID:
                continue
            for challenge in authorization.body.challenges:
                if challenge.typ == "dns-01":
                    return authorization, challenge
        return None, None

    def challenge(self, order):
        authorization, challenge = self.dns_challenge(order)
        if not challenge:
            return None
        domain = authorization.body.identifier.value
        return {"host": challenge.chall.validation_domain_name(domain), "value": challenge.chall.validation(self.key)}

    def start(self, domain):
        if self.order_path.exists():
            order = messages.OrderResource.json_loads(self.order_path.read_text())
        else:
            cert_key = private_key(self.key_path)
            csr = (x509.CertificateSigningRequestBuilder().subject_name(x509.Name([]))
                   .add_extension(x509.SubjectAlternativeName([x509.DNSName(domain)]), critical=False)
                   .sign(cert_key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM))
            order = self.acme_client(register=True).new_order(csr)
            self.order_path.write_text(order.json_dumps())
        return self.challenge(order)

    def finish(self):
        if self.chain_path.exists():
            return True
        order = messages.OrderResource.json_loads(self.order_path.read_text())
        acme = self.acme_client()
        # Refresh authorization before retrying, since the CA may have accepted an earlier answer.
        authorizations = tuple(acme.poll(a)[0] for a in order.authorizations)
        order = order.update(authorizations=authorizations)
        authorization, challenge = self.dns_challenge(order)
        if authorization and authorization.body.status != messages.STATUS_PENDING:
            raise NewCertificateRequestRequired(
                "The certificate authority could not verify the TXT record. Check DNS and start a new certificate request."
            )
        if challenge:
            record = self.challenge(order)
            try:
                records = dns.resolver.resolve(record["host"], "TXT", lifetime=8)
            except (dns.exception.Timeout, dns.resolver.NXDOMAIN, dns.resolver.NoAnswer, dns.resolver.NoNameservers):
                return False
            if not any(b"".join(row.strings).decode() == record["value"] for row in records):
                return False
            if challenge.status == messages.STATUS_PENDING:
                acme.answer_challenge(challenge, challenge.response(self.key))
        try:
            issued = acme.poll_and_finalize(order, deadline=dt.datetime.now() + dt.timedelta(seconds=90))
        except errors.TimeoutError:
            return False
        except errors.ValidationError as error:
            raise NewCertificateRequestRequired(
                "The certificate authority rejected the TXT challenge. Check DNS and start a new certificate request."
            ) from error
        self.chain_path.write_text(issued.fullchain_pem)
        return True

    def restart(self):
        if self.chain_path.exists():
            raise ValueError("A certificate has already been issued.")
        self.order_path.unlink(missing_ok=True)
