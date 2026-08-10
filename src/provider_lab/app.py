from provider_lab.management.app import create_management_app
from provider_lab.provider_gateway.app import create_provider_app
from provider_lab.runtime import Runtime

runtime = Runtime()
provider_app = create_provider_app(runtime)
management_app = create_management_app(runtime)
