# Library Service

The ASAB Library is the concept of shared data content across microservices in the cluster.
In the cluster/cloud microservice architectures, all microservices must have access to unified resources.
The Library provides a read-only interface for listing and reading this content.

The Library is designed to be read-only. It also allows to *"stack"* various libraries into one view (overlayed), merging the content of each library into one united space.

The library can also notify the ASAB microservice about changes, e.g. for automated update/reload.

## Library structure

The library content is organized in a simplified file system manner, with directories and files.

!!! example "Example of the library structure"

	```
	+ /MyDirectory/
		- /MyDirectory/item1.yaml
		- /MyDirectory/item2.json
	+ /AnotherDirectory/
		- /AnotherDirectory/item3.yaml
		+ /AnotherDirectory/Folder/
			- /folder2/Folder/item4.json
	```

!!! warning "Library path rules"

	- Any path must start with "/", including the root path.
	- The directory path must end with "/".
	- The directory name cannot contain ".".
	- The item path must end with a file extension (e.g. ".txt", ".json", ...).


## Layers

The library content can be organized into an unlimited number of **layers**.
Each layer is represented by a **provider** (e.g. filesystem, zookeeper, git, ...) with a specific configuration. Two layers can have the same provider but different base paths.

The layers of the library are like slices of Swiss cheese layered on top of each other.
Only if there is a hole in the top layer can you see the layer that shows through underneath.
It means that files of the upper layer overwrite files with the same path in the lower layers.

<figure markdown>
  ![Illustration of Library layers](/asab/images/library/asab-library.drawio.png)
  <figcaption>Illustration of ASAB Library layers. Green items are visible, grey items are hidden. Moreover, Layer 1 contains .disabled.yaml file containing the list of disabled files.</figcaption>
</figure>

!!! tip

	In the most applications, it is common to create the first layer with *Zookeeper* provider and the layers beneath with *git* or *libsreg* provider. This allows you to quickly modify items of the Library on the first layer.

## Disabling files

The library concept supports multi-tenancy. By default, all items of the library are visible for everyone, but you can disable some of them for specific tenants.

In order to disable some items of the library, create a file `/.disabled.yaml`. This file must be created on the first layer.

In the following example, `file1.txt` is disabled for **tenant-1** and **tenant-2**, `file2.txt` for **tenant-1** and `file3.txt` for every tenant.

```yaml title=".disabled.yaml"
/file1.txt:
	- tenant-1
	- tenant-2
/file2.txt: tenant-1
/file3.txt: '*'
```

!!! warning
	When disabling a file for all tenants with a star, don't forget to close it in quotation marks. Otherwise, YAML would interpret star as an alias. Read more about [anchors and aliases](https://batalin.dev/posts/yaml-anchors-and-aliases/).


## Library service

The library service may exist in multiple instances, with different `paths` setups. 
For that reason, you have to provide a unique `service_name` and there is no default value for that.

Each Library item is represented by `LibraryItem` dataclass. Read more in the [reference section](#asab.library.item.LibraryItem).

!!! example "Example of the use:"

	```python
	import asab
	import asab.library

	class MyApplication(asab.Application):

		async def initialize(self):
			self.LibraryService = asab.library.LibraryService(self, "LibraryService") #(1)!
			self.PubSub.subscribe("Library.ready!", self.on_library_ready) #(2)!

		async def on_library_ready(self, event_name, library): #(3)!

			for item in await self.LibraryService.list("/", recursive=True): #(4)!
				print("*", item)
				if item.type == 'item': #(5)!
					itemio = await self.LibraryService.read(item.name) #(6)!
					if itemio is not None:
						with itemio: #(7)!
							content = itemio.read()
							print("- content: {} bytes".format(len(content)))
					else:
						print("  - (DISABLED)")

	if __name__ == '__main__':
		app = MyApplication()
		app.run()
	```

	1. Initializes the Library Service. Remember to specify a unique `service_name`.
	2. When the Library is initialized, `Library.ready!` PubSub message is emitted. 
	3. The callback has to possess two arguments. `event_name` is the message "Library.ready!", `library` is the specific provider with
	which is the Library initialized.
	4. `list()` method returns list of `LibraryItem`s. For more information, see the reference section.
	5. `item.type` can be either 'item' or 'dir'.
	6. `read()` coroutine returns item IO object or None if the file is disabled.
	7. Item IO object is used as a context manager.


!!! example "Example of the library configuration:"

	``` ini
	[library]
	providers:
		provider+1://...
		provider+2://...
		provider+3://...
	```


## PubSub messages

The Library is created in `not-ready` state. After the connection with the technologies behind is established, every library provider changes its state to `ready`.
The Library switches to `ready` state after all its providers are ready.

If some of the providers is disconnected, the Library switches to `not-ready` state again till the connection is reestablished.

Every time the Library changes its state, `PubSub` message is published, with the arguments `provider` and `path`.

| Message | Published when... |
| --- | --- |
| `Library.not_ready!` | at least one provider is not ready. |
| `Library.ready!` | all of the providers are ready. |
| `Library.change!` | the content of the Library has changed. |

## Readiness and Contract Notes

The public read-side methods are not all gated in exactly the same way:

- `read()` checks readiness immediately and raises `LibraryNotReadyError` when any provider is not ready.
- `open()` and `list()` wait on `Library.ready!` and then raise `LibraryNotReadyError` on timeout.
- `subscribe()` also requires the library to be ready before it fans out to providers, but it stays fail-fast rather than waiting internally.
- `find()` also checks readiness immediately before it delegates to providers.

The current merged `subscribe()` target contract is:

- `target=None` or `target="global"` watches the global path.
- `target="tenant"` watches tenant-scoped paths.
- `target=("tenant", "<tenant-id>")` watches one explicit tenant scope.
- `target="personal"` watches the current `(tenant, credentials)` context.
- `target=("personal", "<credentials-id>")` watches one explicit personal scope under the current tenant.

During bootstrap, services that must install subscriptions before continuing should wait for
`Library.ready!` or call `wait_for_library_ready()` first and only then call `subscribe()`.
That waiting policy lives at the call site; `subscribe()` itself remains a fail-fast registration call.

The top-most provider owns the read-side metadata files:

- `/.disabled.yaml`
- `/.favorites.yaml`

Those files are reloaded from the first provider on readiness transitions and on the periodic `Application.tick/60!` refresh.
Changes in `/.disabled.yaml` may also trigger `Library.change!` when the disabled diff affects an active subscription path.


## Notification on changes

Some providers are able to detect changes of the library items.

!!! example

	```python
	class MyApplication(asab.Application):

	async def initialize(self):
		self.PubSub.subscribe("Library.ready!", self.on_library_ready
		self.PubSub.subscribe("Library.change!", self.on_library_change)

	async def on_library_ready(self, event_name, library=None):
		await self.LibraryService.subscribe(["/asab"]) #(1)!

	def on_library_change(self, message, provider, path): #(2)!
		print("New changes in the library found by provider: '{}'".format(provider))
	```

	1. `self.LibraryService.subscribe()` method takes either a single path as a string or multiple paths in list and watches for changes in them.
	2. This coroutine takes three arguments: `message` (`Library.change!` in this case), `provider` (name of the provider that has detected changes) and `path` (the path where changes were made).

!!! info

	Note that the some of the providers detect changes immediately while others detect them periodically. For example, *git provider* checks the remote repository on every application tick (once per minute) and pulls it when the configured pull interval has elapsed; only after that the changes can be detected.


## Providers

The list of available providers:

| Provider | Read the content | Notify on changes |
| --- | :---: | :---: |
| Filesystem | :material-check: | :material-check: |
| Apache Zookeeper | :material-check: | :material-check: |
| Microsoft Azure Storage | :material-check: | :material-close: |
| Git | :material-check:  | :material-check: |
| Libraries repository | :material-check: | :material-close: |

### Filesystem

The most basic provider that reads data from the local filesystem. 
The notification on changes functionality is available only for Linux systems,
as it uses [inotify](https://en.wikipedia.org/wiki/Inotify).

!!! example "Configuration examples:"

	```ini
	[library]
	providers: /home/user/directory
	```

	```ini
	[library]
	providers: ./this_directory
	```

	```ini
	[library]
	providers: file:///home/user/directory
	```

### Apache Zookeeper

ZooKeeper as a consensus technology is vital for microservices in the
cluster.

There are several configuration strategies:

1)  Configuration from `[zookeeper]` section.

```ini
[zookeeper]
servers=zookeeper-1:2181,zookeeper-2:2181,zookeeper-3:2181
path=/library

[library]
providers:
	zk://
```

2)  Specify a path of a ZooKeeper node where only library lives.

```ini
[zookeeper]
servers=zookeeper-1:2181,zookeeper-2:2181,zookeeper-3:2181
path=/else

[library]
providers:
	zk:///library
```

``` ini
[zookeeper]
servers=zookeeper-1:2181,zookeeper-2:2181,zookeeper-3:2181
path=/else

[library]
providers:
	zk:///
```

3)  Configuration from the URL in the `[library]` section.

``` ini
[library]
providers:
	zk://zookeeper-1:2181,zookeeper-2:2181,zookeeper-3:2181/library
```

4)  Configuration from `[zookeeper]` section and joined
	[path]{.title-ref} from `[zookeeper]` and `[library]` sections.

	> The resulting path will be [/else/library]{.title-ref}.

``` ini
[zookeeper]
servers=zookeeper-1:2181,zookeeper-2:2181,zookeeper-3:2181
path=/else

[library]
providers:
	zk://./library
```

If a `path` from the `[zookeeper]` section is missing, an application class name will be used, e.g.
`/BSQueryApp/library`.


## Working with target=tenant Layers

The ASAB Library supports multi-tenancy, allowing you to manage and separate content specific to different tenants within layers in library. To handle tenant-specific contexts, use `Tenant.set()` to set the context and `Tenant.reset()` to reset it after processing.

### Tenant-specific files in the library content

The library content can hold global files together with files for any number of tenants and users. Put those files at the library root. The target root is `/.tenants/<tenant-id>/` or `/.personal/<tenant-id>/<credentials-id>/`. The path after that root is the library path the application reads.

| Target | Path under the library root | Used when |
| --- | --- | --- |
| Global | `/Dashboards/overview.yaml` | This file is the fallback for every tenant |
| Tenant | `/.tenants/<tenant-id>/Dashboards/overview.yaml` | The `Tenant` context is that tenant |
| Personal | `/.personal/<tenant-id>/<credentials-id>/Dashboards/overview.yaml` | The tenant context and the credentials context are both set |

`LibraryService.read()` checks providers in configured layer order; within each overlay-aware provider, it tries personal, then tenant, then global. A missing tenant or credentials context skips the corresponding target. `LibraryService.list()` merges entries with the same library path into one `LibraryItem`, combining their `layers` metadata. A directory that exists only under `/.tenants/` or `/.personal/` is still listed. Names that start with `.` stay hidden, so `.tenants` and `.personal` do not appear as library items.

!!! example "Files at the library root"

	```text
	Dashboards/
	  overview.yaml
	.tenants/
	  acme/
	    Dashboards/
	      overview.yaml
	  globex/
	    Parsers/
	      custom.yaml
	.personal/
	  acme/
	    user-42/
	      Dashboards/
	        overview.yaml
	```

	`Dashboards/overview.yaml` is the global file. `read("/Dashboards/overview.yaml")` returns `.tenants/acme/Dashboards/overview.yaml` for tenant `acme`, and `.personal/acme/user-42/Dashboards/overview.yaml` for credentials `user-42` in that tenant. `.tenants/globex/Parsers/custom.yaml` is an additional file for tenant `globex`. When a global file and a tenant or personal file both exist, `list()` returns each of them.

With the tenant context set to `acme`, `read("/Dashboards/overview.yaml")` returns the file from `.tenants/acme/Dashboards/overview.yaml`. With no tenant context, the same call returns `Dashboards/overview.yaml`. For tenant `globex`, `list("/Parsers/")` includes `custom.yaml`.

```python
import asab.contextvars

tenant_context = asab.contextvars.Tenant.set("acme")
try:
    itemio = await self.LibraryService.read("/Dashboards/overview.yaml")
finally:
    asab.contextvars.Tenant.reset(tenant_context)
```

`/.disabled.yaml` hides an existing item for selected tenants. A file under `/.tenants/` supplies content for one tenant.

!!! warning

	The filesystem, libsreg, and ZooKeeper providers read `/.tenants/` and `/.personal/`. For now, the git provider reads only the global files in the clone.

### Implementing Tenant-Specific Logic in Your Application

To handle tenant-specific logic, make sure the `AuthService` is present in `app.py`:

```
# Install the AuthService for tenant-based authentication
self.AuthService = asab.web.auth.AuthService(self)
self.AuthService.install(self.WebContainer)
```

### Example: Processing Multiple Tenants

The following example demonstrates how to iterate through multiple tenants, setting and resetting the tenant context for each one:

```
import asab.contextvars

async def process_tenants(self):
    for tenant in self.Tenants:
        # Set the tenant context
        tenant_context = asab.contextvars.Tenant.set(tenant)
        try:
            # Process tenant-specific logic here
            print(f"Processing workflows for tenant: {tenant}")
        finally:
            # Reset the tenant context
            asab.contextvars.Tenant.reset(tenant_context)
```

In this method:
- `Tenant.set(tenant)` establishes the context for the current tenant.
- `Tenant.reset(tenant_context)` ensures the context is cleared after processing, preventing any unintended carryover.

### Example: Handling a Single Tenant

If you need to handle only one tenant context, the process is straightforward:

```
import asab.contextvars

async def process_single_tenant(self, tenant):
    tenant_context = asab.contextvars.Tenant.set(tenant)
    try:
        # Perform operations for the tenant
        print(f"Processing data for tenant: {tenant}")
    finally:
        asab.contextvars.Tenant.reset(tenant_context)
```


### Microsoft Azure Storage

You can configure the microservice to read from the Microsoft Azure Storage container.

Configuration:

``` ini
[library]
providers: azure+https://ACCOUNT-NAME.blob.core.windows.net/BLOB-CONTAINER
```

If Container Public Access Level is not set to *"Public access"*, then
*"Access Policy"* must be created with *"Read"* and *"List"* permissions
and *"Shared Access Signature" (SAS)* query string must be added to a
URL in a configuration:

``` ini
[library]
providers: azure+https://ACCOUNT-NAME.blob.core.windows.net/BLOB-CONTAINER?sv=2020-10-02&si=XXXX&sr=c&sig=XXXXXXXXXXXXXX
```

### Git repository

!!! warning

	Connection to git repositories requires
	[pygit2](https://www.pygit2.org/) library to be installed.

	```shell
	pip install pygit2
	```

For now, the git provider reads only the global files in the clone. It does not apply `/.tenants/` or `/.personal/`.

Please follow this format in the configuration:

``` ini
[library]
providers: git+http(s)://<username>:<deploy-token>@<path>#<branch>
```

!!! example "Cloning from GitHub repository:"

	Using a public repository from GitHub, the configuration may look like
	this:

	``` ini
	[library]
	providers: git+https://github.com/john/awesome_project.git
	```

!!! example "Using custom branch:"

	Use hash `#<branch-name>` to clone a repository from a
	selected branch:

	``` ini
	[library]
	providers: git+https://github.com/john/awesome_project.git#name-of-the-branch
	```

#### Pull interval

The git provider checks the remote repository periodically and pulls the
changes, so that the library content stays up to date. The provider evaluates
the check on every application tick (once per minute), but an actual pull
happens only when the time since the last pull is at least the configured
pull interval.

The default pull interval is **12 hours**. You can change it per provider by
appending `#pull=<interval>` to the provider URL, after the branch. The URL
contains only one `#` that starts the fragment; the second `#` separates the
branch from `pull=` inside that fragment.

``` ini
[library]
providers: git+https://<username>:<deploy-token>@<path>#<branch>#pull=<interval>
```

!!! example "Custom pull interval:"

	``` ini
	[library]
	providers: git+https://github.com/john/awesome_project.git#name-of-the-branch#pull=10m
	```

The interval is parsed by `asab.utils.convert_to_seconds()`, which accepts a
number of seconds or a value with a unit: `ms`, `s`, `m`, `h`, `d`, `w`,
`M` (months), or `y` (years). A value without a unit is treated as seconds.

Because the check runs once per minute, an interval shorter than 1 minute is
effectively clamped to 1 minute.

#### Deploy tokens in GitLab

GitLab uses deploy tokens to enable authentication of deployment tasks,
independent of a user account. Authentication through deploy tokens is
the only supported option for now.

If you want to create a deploy token for your GitLab repository, follow
these steps from the
[manual](https://docs.gitlab.com/ee/user/project/deploy_tokens/#create-a-deploy-token):

1.  Go to **Settings > Repository > Deploy tokens** section in your
	repository. (Note that you have to possess a *"Maintainer"* or
	*"Owner"* role for the repository.)
2.  Expand the **"Deploy tokens"** section. The list of current Active
	Deploy Tokens will be displayed.
3.  Complete the fields and scopes. We recommend a custom *"username"*,
	as you will need it later for the URL in the configuration.
4.  Record the deploy token's values *before leaving or refreshing the
	page*! After that, you cannot access it again.

After the deploy token is created, use the URL for the repository in the
following format:

``` ini
[library]
providers: git+https://<username>:<deploy_token>@gitlab.example.com/john/awesome_project.git
```

#### Where does the repository clone?

The git provider clones the repository into a temporary directory. The
default path for the cloned repository is
`/tmp/asab.library.git/` and it can be changed manually:

``` ini
[library:git]
repodir=path/to/repository/cache
```

### Libraries repository

The `libsreg` provider downloads the content from the _distribution URL_.
The distribution URL points to HTTP(S) server where _content archives_ are published.
The extracted archive is the library root. Add tenant and personal files as described in [Tenant-specific files in the library content](#tenant-specific-files-in-the-library-content).

!!! example "Configuration examples:"

	```ini
	[library]
	providers: libsreg+https://libsreg.example.com/my-library
	```

!!! example "More than one distribution server can be specified:"

	```ini
	[library]
	providers: libsreg+https://libsreg1.example.com,libsreg2.example.com/my-library
	```

	This variant provides more resiliency against a distribution server unavailability.

A structure of the distribution server filesystem:

```
+ /my-library/
  - my-library-master.tar.xz
  - my-library-master.tar.xz.sha256
  - my-library-production.tar.xz
  - my-library-production.tar.xz.sha256
  - my-library-v43.41.tar.xz
  - my-library-v43.41.tar.xz.sha256
  ...
```

* `*.tar.xz`: This is the TAR/XZ archive of the actual content
* `*.tar.xz.sha256`: SHA256 checksum of the archive

The structure of the distribution is as follows:

`/{archname}/{archname}-{version}.tar.xz`

* `archname`: A name of the distribution archive, `my-library` in the example above
* `version`: A version of the distribution archive, `master`, `production` are typically GIT branches, `v43.41` is a GIT tag.


!!! tip

	This provider is designed to use Microsoft Azure Storage as a distribution point.
	Is is assumed that the content archives are uploaded to the distribution point using CI/CD.



## Reference

::: asab.library.LibraryService

::: asab.library.item.LibraryItem
