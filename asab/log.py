import asyncio
import datetime
import errno
import logging
import logging.handlers
import json
import os
import pprint
import queue
import re
import socket
import sys
import time
import traceback
import urllib.parse

from .config import Config
from .timer import Timer
from .utils import running_in_container


LOG_NOTICE = 25
"""
Info log level that is visible in non-verbose mode. It should not be used for warnings and errors.
"""

logging.addLevelName(LOG_NOTICE, "NOTICE")

_NAME_TO_LEVEL = {
	"NOTSET": logging.NOTSET,
	"NOT SET": logging.NOTSET,
	"NOT_SET": logging.NOTSET,
	"DEBUG": logging.DEBUG,
	"INFO": logging.INFO,
	"NOTICE": LOG_NOTICE,
	"LOG_NOTICE": LOG_NOTICE,
	"LOG NOTICE": LOG_NOTICE,
	"WARNING": logging.WARNING,
	"WARN": logging.WARNING,
	"ERROR": logging.ERROR,
	"FATAL": logging.CRITICAL,
	"CRITICAL": logging.CRITICAL,
}


class Logging(object):


	def __init__(self, app):
		self.RootLogger = logging.getLogger()

		self.ConsoleHandler = None
		self.FileHandler = None
		self.SyslogHandler = None

		if not self.RootLogger.hasHandlers():

			# Add console logger if needed
			if os.isatty(sys.stdout.fileno()) or os.environ.get('ASABFORCECONSOLE', '0') != '0' or Config.getboolean("logging:console", "enabled"):
				self._configure_console_logging()

			# Initialize file handler
			file_path = Config["logging:file"]["path"]

			if len(file_path) > 0:

				# Ensure file path
				directory = os.path.dirname(file_path)
				if not os.path.exists(directory):
					os.makedirs(directory)

				self.FileHandler = logging.handlers.RotatingFileHandler(
					file_path,
					backupCount=Config.getint("logging:file", "backup_count"),
					maxBytes=Config.getint("logging:file", "backup_max_bytes"),
				)
				self.FileHandler.setLevel(logging.DEBUG)
				self.FileHandler.setFormatter(StructuredDataFormatter(
					fmt=Config["logging:file"]["format"],
					datefmt=Config["logging:file"]["datefmt"],
					sd_id=Config["logging"]["sd_id"],
				))
				self.RootLogger.addHandler(self.FileHandler)

				rotate_every = Config.get("logging:file", "rotate_every")
				if rotate_every != '':
					rotate_every = re.match(r"^([0-9]+)([dMHs])$", rotate_every)
					if rotate_every is not None:
						i, u = rotate_every.groups()
						i = int(i)
						if i <= 0:
							self.RootLogger.error("Invalid 'rotate_every' configuration value.")
						else:
							if u == 'H':
								i = i * 60 * 60
							elif u == 'M':
								i = i * 60
							elif u == 'd':
								i = i * 60 * 60 * 24
							elif u == 's':
								pass

							# PubSub is not ready at this moment, we need to create timer in a future
							async def schedule(app, interval):
								self.LogRotatingTime = Timer(app, self._on_tick_rotate_check, autorestart=True)
								self.LogRotatingTime.start(i)
							asyncio.ensure_future(schedule(app, i))

					else:
						self.RootLogger.error("Invalid 'rotate_every' configuration value.")

			# Initialize syslog
			if Config["logging:syslog"].getboolean("enabled"):

				address = Config["logging:syslog"]["address"]

				if address[:1] == '/':
					self.SyslogHandler = AsyncIOHandler(app.Loop, socket.AF_UNIX, socket.SOCK_DGRAM, address)

				else:
					url = urllib.parse.urlparse(address)

					if url.scheme == 'tcp':
						self.SyslogHandler = AsyncIOHandler(app.Loop, socket.AF_INET, socket.SOCK_STREAM, (
							url.hostname if url.hostname is not None else 'localhost',
							url.port if url.port is not None else logging.handlers.SYSLOG_UDP_PORT
						))

					elif url.scheme == 'udp':
						self.SyslogHandler = FormatingDatagramHandler(
							url.hostname if url.hostname is not None else 'localhost',
							url.port if url.port is not None else logging.handlers.SYSLOG_UDP_PORT
						)

					elif url.scheme == 'unix-connect':
						self.SyslogHandler = AsyncIOHandler(app.Loop, socket.AF_UNIX, socket.SOCK_STREAM, url.path)

					elif url.scheme == 'unix-sendto':
						self.SyslogHandler = AsyncIOHandler(app.Loop, socket.AF_UNIX, socket.SOCK_DGRAM, url.path)

					else:
						self.RootLogger.warning("Invalid logging:syslog address '{}'".format(address))
						address = None

				if self.SyslogHandler is not None:
					self.SyslogHandler.setLevel(logging.DEBUG)
					format = Config["logging:syslog"]["format"]
					if format == 'm':
						self.SyslogHandler.setFormatter(MacOSXSyslogFormatter(sd_id=Config["logging"]["sd_id"]))
					elif format == '5':
						self.SyslogHandler.setFormatter(SyslogRFC5424Formatter(sd_id=Config["logging"]["sd_id"]))
					elif format == '5micro':
						self.SyslogHandler.setFormatter(SyslogRFC5424microFormatter(sd_id=Config["logging"]["sd_id"]))
					elif format == 'json':
						self.SyslogHandler.setFormatter(JSONFormatter())
					else:
						self.SyslogHandler.setFormatter(SyslogRFC3164Formatter(sd_id=Config["logging"]["sd_id"]))
					self.RootLogger.addHandler(self.SyslogHandler)

			# No logging is configured
			if self.ConsoleHandler is None and self.FileHandler is None and self.SyslogHandler is None:
				# Let's check if we run in Docker and if so, then log on stderr
				if running_in_container():
					self._configure_console_logging()

		else:
			self.RootLogger.warning("Logging seems to be already configured. Proceed with caution.")

		if Config["logging"].getboolean("verbose"):
			self.RootLogger.setLevel(2)
		else:
			level_name = Config["logging"]["level"].upper()
			try:
				self.RootLogger.setLevel(_NAME_TO_LEVEL.get(level_name, level_name))
			except ValueError:
				L.error("Cannot detect logging level", struct_data={"level": level_name})

		# Fine-grained log level configurations
		levels = Config["logging"].get('levels')
		for level_line in levels.split('\n'):
			level_line = level_line.strip()
			if len(level_line) == 0 or level_line.startswith('#') or level_line.startswith(';'):
				# line starts with a comment
				continue
			try:
				logger_name, level_name = level_line.split(None, 1)
			except ValueError:
				L.error("Cannot read line in '[logging] levels' section, expected format: 'logger_name level_name'", struct_data={"line": level_line})
				continue
			level = _NAME_TO_LEVEL.get(level_name.upper(), level_name.upper())
			try:
				logging.getLogger(logger_name).setLevel(level)
			except ValueError:
				L.error("Cannot detect logging level for logger", struct_data={"level": level_name, "logger": logger_name})

	def rotate(self):
		if self.FileHandler is not None:
			self.RootLogger.log(LOG_NOTICE, "Rotating logs")
			self.FileHandler.doRollover()


	async def _on_tick_rotate_check(self):
		if self.FileHandler is not None:
			if self.FileHandler.stream.tell() > 1000:
				self.rotate()


	def _configure_console_logging(self):
		self.ConsoleHandler = logging.StreamHandler(stream=sys.stderr)

		# Disable colors when running in container
		if running_in_container():
			self.ConsoleHandler.setFormatter(StructuredDataFormatter(
				fmt=Config["logging:console"]["format"],
				datefmt=Config["logging:console"]["datefmt"],
				sd_id=Config["logging"]["sd_id"],
				use_color=False
			))
		else:
			self.ConsoleHandler.setFormatter(StructuredDataFormatter(
				fmt=Config["logging:console"]["format"],
				datefmt=Config["logging:console"]["datefmt"],
				sd_id=Config["logging"]["sd_id"],
				use_color=True
			))

		self.ConsoleHandler.setLevel(logging.DEBUG)
		self.RootLogger.addHandler(self.ConsoleHandler)


class _StructuredDataLogger(logging.Logger):
	'''
This class extends a default python logger class, specifically by adding ``struct_data`` parameter to logging functions.
It means that you can use expressions such as ``logger.info("Hello world!", struct_data={'key':'value'})``.
	'''

	def _log(self, level, msg, args, exc_info=None, struct_data=None, extra=None, stack_info=False):
		if struct_data is not None:
			if extra is None:
				extra = dict()
			extra['_struct_data'] = struct_data

		super()._log(level, msg, args, exc_info=exc_info, extra=extra, stack_info=stack_info)


logging.setLoggerClass(_StructuredDataLogger)

# Must be created after `setLoggerClass`, otherwise it does not accept `struct_data`
L = logging.getLogger(__name__)


class StructuredDataFormatter(logging.Formatter):
	'''
	The logging formatter that renders log messages that includes structured data.
	'''

	empty_sd = ""
	BLACK, RED, GREEN, YELLOW, BLUE, MAGENTA, CYAN, WHITE = range(8)


	def __init__(self, facility=16, fmt=None, datefmt=None, style='%', sd_id='sd', use_color: bool = False):
		# Because of custom formatting, the style is set to percent style and cannot be changed.
		style = '%'
		super().__init__(fmt, datefmt, style)
		self.SD_id = sd_id
		self.Facility = facility
		self.UseColor = use_color

	def formatMessage(self, record):
		values = record.__dict__.copy()
		values["struct_data"] = self.render_struct_data(values.get("_struct_data"))

		# The Priority value is calculated by first multiplying the Facility number by 8 and then adding the numerical value of the Severity.
		if record.levelno <= logging.DEBUG:
			severity = 7  # Debug
			color = self.BLUE
		elif record.levelno <= logging.INFO:
			severity = 6  # Informational
			color = self.GREEN
		elif record.levelno <= LOG_NOTICE:
			severity = 5  # Notice
			color = self.CYAN
		elif record.levelno <= logging.WARNING:
			severity = 4  # Warning
			color = self.YELLOW
		elif record.levelno <= logging.ERROR:
			severity = 3  # Error
			color = self.RED
		elif record.levelno <= logging.CRITICAL:
			severity = 2  # Critical
			color = self.MAGENTA
		else:
			severity = 1  # Alert
			color = self.WHITE

		if self.UseColor:
			levelname = record.levelname
			levelname_color = _COLOR_SEQ % (30 + color) + levelname + _RESET_SEQ
			values["levelname"] = levelname_color

		values["priority"] = (self.Facility << 3) + severity

		# We use percent style formatting only
		return self._fmt % values

	def formatTime(self, record, datefmt=None):
		'''
		Return the creation time of the specified LogRecord as formatted text.
		'''

		try:
			ct = datetime.datetime.fromtimestamp(record.created)
			if datefmt is not None:
				s = ct.strftime(datefmt)
			else:
				t = ct.strftime("%Y-%m-%d %H:%M:%S")
				s = "%s.%03d" % (t, record.msecs)
			return s
		except Exception as e:
			# Logging from inside a formatter would recurse into this formatter
			print("Error when formatting log time: {}".format(e), file=sys.stderr)
			return str(record.created)


	def render_struct_data(self, struct_data):
		'''
		Return the string with structured data.
		'''

		if struct_data is None:
			return self.empty_sd

		else:
			return "[{sd_id} {sd_params}] ".format(
				sd_id=self.SD_id,
				sd_params=" ".join(['{}="{}"'.format(key, val) for key, val in struct_data.items()]))



def _loop_exception_handler(loop, context):
	'''
	This is an logging exception handler for asyncio.
	It's purpose is to nicely log any unhandled excpetion that arises in the asyncio tasks.
	'''

	exception = context.pop('exception', None)

	message = context.pop('message', '')
	if len(message) > 0:
		message += '\n'

	if len(context) > 0:
		message += pprint.pformat(context)

	if exception is not None:
		ex_traceback = exception.__traceback__
		tb_lines = [line.rstrip('\n') for line in traceback.format_exception(exception.__class__, exception, ex_traceback)]
		message += '\n' + '\n'.join(tb_lines)

	logging.getLogger().error(message)


class MacOSXSyslogFormatter(StructuredDataFormatter):
	"""
	It implements Syslog formatting for Mac OSX syslog (aka format ``m``).
	"""

	def __init__(self, fmt=None, datefmt=None, style='%', sd_id='sd'):
		fmt = '<%(priority)s>%(asctime)s {app_name}[{proc_id}]: %(levelname)s %(name)s %(struct_data)s%(message)s\000'.format(
			app_name=Config["logging"]["app_name"],
			proc_id=os.getpid(),
		)

		# Initialize formatter
		super().__init__(fmt=fmt, datefmt='%b %d %H:%M:%S', style=style, sd_id=sd_id)


class SyslogRFC3164Formatter(StructuredDataFormatter):
	"""
	Implementation of a legacy or BSD Syslog (RFC 3164) formatting (aka format ``3``).
	"""

	def __init__(self, fmt=None, datefmt=None, style='%', sd_id='sd'):
		fmt = '<%(priority)s>%(asctime)s {hostname} {app_name}[{proc_id}]:%(levelname)s %(name)s %(struct_data)s%(message)s\000'.format(
			app_name=Config["logging"]["app_name"],
			hostname=socket.gethostname(),
			proc_id=os.getpid(),
		)

		# Initialize formatter
		super().__init__(fmt=fmt, datefmt='%b %d %H:%M:%S', style=style, sd_id=sd_id)


class SyslogRFC5424Formatter(StructuredDataFormatter):
	"""
	It implements Syslog formatting for Mac OSX syslog (aka format ``5``).
	"""

	empty_sd = " "

	def __init__(self, fmt=None, datefmt=None, style='%', sd_id='sd'):
		fmt = '<%(priority)s>1 %(asctime)s.%(msecs)dZ {hostname} {app_name} {proc_id} %(name)s [log l="%(levelname)s"]%(struct_data)s%(message)s'.format(
			app_name=Config["logging"]["app_name"],
			hostname=socket.gethostname(),
			proc_id=os.getpid(),
		)

		# Initialize formatter
		super().__init__(fmt=fmt, datefmt='%Y-%m-%dT%H:%M:%S', style=style, sd_id=sd_id)

		# Convert time to GMT
		self.converter = time.gmtime


class SyslogRFC5424microFormatter(StructuredDataFormatter):
	"""
	It implements Syslog formatting for syslog (aka format ``micro``) in RFC5424micro format.
	"""

	empty_sd = "-"

	def __init__(self, fmt=None, datefmt=None, style='%', sd_id='sd'):
		fmt = '<%(priority)s>1 %(asctime)sZ {hostname} {app_name} {proc_id} %(name)s [log l="%(levelname)s"]%(struct_data)s%(message)s'.format(
			app_name=Config["logging"]["app_name"],
			hostname=socket.gethostname(),
			proc_id=os.getpid(),
		)

		super().__init__(fmt=fmt, datefmt='%Y-%m-%dT%H:%M:%S.%f', style=style, sd_id=sd_id)
		self.converter = time.gmtime

	def default(self, o):
		if isinstance(o, datetime.datetime):
			if o.tzinfo == datetime.timezone.utc:
				# isoformat ends with "+00:00", replace it with "Z"
				return o.isoformat()[:-6] + "Z"
			elif o.tzinfo is not None:
				# The datetime object is timezone-aware but not UTC
				# NOT WANTED, using non-UTC timestamps is not recommended
				return o.isoformat()
			else:
				# The datetime object is timezone-naive -> interpret it as UTC
				return o.isoformat() + "Z"

		# If obj is not json serializable, convert it to string
		try:
			return str(o)
		except Exception:
			raise TypeError("Error when logging. Object of type {} is not JSON serializable.".format(type(o)))


class JSONFormatter(logging.Formatter):

	def __init__(self):
		self.Enricher = {}
		instance_id = os.environ.get("INSTANCE_ID")
		service_id = os.environ.get("SERVICE_ID")
		node_id = os.environ.get("NODE_ID")
		hostname = socket.gethostname()
		if instance_id is not None:
			self.Enricher["instance_id"] = instance_id
		if service_id is not None:
			self.Enricher["service_id"] = service_id
		if node_id is not None:
			self.Enricher["node_id"] = node_id
		if hostname is not None:
			self.Enricher["hostname"] = hostname

	def _default(self, obj):
		if isinstance(obj, datetime.datetime):
			if obj.tzinfo == datetime.timezone.utc:
				return obj.isoformat()[:-6] + "Z"
			elif obj.tzinfo is not None:
				return obj.isoformat()
			else:
				return obj.isoformat() + "Z"

		# Try to convert the object to a string
		try:
			return str(obj)
		except Exception:
			raise TypeError("Error when logging. Object {} of type {} is not JSON serializable.".format(obj, type(obj)))


	def format(self, record):
		r_copy = record.__dict__.copy()
		r_copy.update(self.Enricher)
		return json.dumps(r_copy, default=self._default)


class FormatingDatagramHandler(logging.handlers.DatagramHandler):

	def __init__(self, host, port):
		super().__init__(host, port)

	def emit(self, record):
		"""
		Add formatting to DatagramHandler. See https://docs.python.org/3/library/logging.handlers.html
		"""
		try:
			msg = self.format(record).encode('utf-8')
			self.send(msg)
		except Exception:
			self.handleError(record)


class AsyncIOHandler(logging.Handler):
	"""
	A logging handler similar to a standard `logging.handlers.SocketHandler` that utilizes `asyncio`.
	It implements a queue for decoupling logging from a networking. The networking is fully event-driven via `asyncio` mechanisms.
	"""

	def __init__(self, loop, family, sock_type, address, facility=logging.handlers.SysLogHandler.LOG_LOCAL1):
		logging.Handler.__init__(self)

		self._family = family
		self._type = sock_type
		self._address = address
		self._loop = loop

		self._max_frame_size = Config["logging:syslog"].getint("max_frame_size", 8192)
		self._reconnect_interval = Config["logging:syslog"].getseconds("reconnect_interval", 5)

		self._socket = None
		self._reporting_error = False
		self._reconnect_handle = None
		# Frame currently being written, and how many of its bytes are already on the socket.
		self._unsent = None
		self._unsent_offset = 0
		self._reset()

		self._queue = queue.Queue()

		self._loop.call_soon(self._connect, self._loop)


	def _error(self, message, struct_data):
		"""
		Report a syslog failure without re-entering this handler.

		`L` propagates to the root logger, which delivers the record back here.
		`emit` skips it while `_reporting_error` is set so a broken socket cannot
		recurse. Console and file handlers still receive that record. If neither
		is installed, the guard would drop the diagnostic, so write it to stderr.
		"""
		if not self._another_handler_installed():
			details = " ".join('{}="{}"'.format(key, value) for key, value in struct_data.items())
			sys.stderr.write("ERROR asab.log [{}] {}\n".format(details, message))
			sys.stderr.flush()
			return

		self.acquire()
		try:
			self._reporting_error = True
			L.error(message, struct_data=struct_data)
		finally:
			self._reporting_error = False
			self.release()


	def _another_handler_installed(self):
		logger = L
		while logger is not None:
			for handler in list(logger.handlers):
				if handler is not self:
					return True
			if not logger.propagate:
				return False
			logger = logger.parent
		return False


	def _reset(self, reconnect=False):
		"""Close the socket and optionally schedule a reconnect.

		Cleanup from initialization and from the start of `_connect` passes
		`reconnect=False`. Recovery from a failed handshake or a peer close
		passes `reconnect=True`, which retries through `_connect` after
		`logging:syslog` `reconnect_interval` seconds until a connection is up.

		The handler lock is held across the frame rewind and the socket close.
		`emit` updates the pending frame and its offset under the same lock, so
		a reset cannot observe a partial write before that offset is stored.
		A stored frame is rewound to offset 0 before reconnect, and the new
		socket sends it from the beginning.
		"""
		self.acquire()
		try:
			self._write_ready = False
			# The dropped stream took any prefix already written, so resend the whole frame.
			if self._unsent is not None:
				self._unsent_offset = 0
			if self._socket is not None:
				self._loop.remove_writer(self._socket)
				self._loop.remove_reader(self._socket)
				self._socket.close()
				self._socket = None
			if reconnect:
				self._schedule_reconnect()
		finally:
			self.release()


	def _schedule_reconnect(self):
		if self._reconnect_handle is not None:
			return
		# TODO: call_later is not thread-safe and fails if the loop is already closed.
		# Scheduling a reconnect while the application is starting or stopping still needs a safe path.
		self._reconnect_handle = self._loop.call_later(
			self._reconnect_interval, self._connect, self._loop
		)


	def _cancel_reconnect(self):
		if self._reconnect_handle is not None:
			self._reconnect_handle.cancel()
			self._reconnect_handle = None


	def _connect(self, loop):
		"""Initiate a non-blocking socket connection to the syslog address.

		Behavior:
			- Immediate connection: Registers `_on_write` and `_on_read` callbacks.
			- Async handshake (`BlockingIOError` with `EINPROGRESS`): Registers only
				`_on_connect_complete` as a writer.
			- Unix-stream `EAGAIN`: `connect()` did not start a handshake because the
				listen backlog is full. The socket stays unconnected, is reported
				writable, and `SO_ERROR` stays 0, so the completion callback would
				treat the failure as success. `connect()` on that same socket does
				not recover. Logs the error, closes the socket, and schedules another
				attempt.
			- Failure: Logs the error (bypassing this handler), closes the socket,
				and schedules another attempt.

		Note:
			Reader registration is deferred during async handshakes because a failed
			connection (e.g., `ECONNREFUSED`) marks the socket both readable and
			writable; firing `_on_read` early would close the socket and leave a
			dangling writer callback on the event loop.
		"""
		# Drop a pending retry. This attempt owns the connection from here;
		# a later failure schedules the next one.
		self._cancel_reconnect()
		self._reset()

		try:
			self._socket = socket.socket(self._family, self._type)
			self._socket.setblocking(0)
			self._socket.connect(self._address)
		except BlockingIOError as exc:
			if (
				exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK)
				and self._family == socket.AF_UNIX
				and self._type == socket.SOCK_STREAM
			):
				self._error("Error when opening syslog connection", struct_data={"target": self._address, "error": str(exc)})
				self._reset(reconnect=True)
				return
			self._loop.add_writer(self._socket, self._on_connect_complete)
			return
		except Exception as e:
			self._error("Error when opening syslog connection", struct_data={"target": self._address, "error": str(e)})
			self._reset(reconnect=True)
			return

		self._loop.add_writer(self._socket, self._on_write)
		self._loop.add_reader(self._socket, self._on_read)

	def _on_connect_complete(self):
		"""Verify asynchronous connection completion and transition to writing.

		Triggered when the connecting socket becomes writable.

		Steps:
			1. Deregisters itself from the event loop's writer callbacks.
			2. Queries `SO_ERROR` via `getsockopt`, since writability alone
				indicates completion rather than success.
			3. Calls `_on_write` if `SO_ERROR == 0`, or logs the error
				(bypassing this handler) and reconnects via `_reset`.
		"""
		if self._socket is None:
			return
		self._loop.remove_writer(self._socket)
		try:
			err = self._socket.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
		except OSError as e:
			self._error("Error when opening syslog connection", struct_data={"target": self._address, "error": str(e)})
			self._reset(reconnect=True)
			return
		if err != 0:
			self._error("Error when opening syslog connection", struct_data={"target": self._address, "error": os.strerror(err)})
			self._reset(reconnect=True)
			return
		self._on_write()

	def _write_from(self, payload, offset):
		"""Send `payload` from `offset`. Returns `(offset, error)`.

		`BlockingIOError` is backpressure: `error` is None and `offset` stays short.
		A datagram is sent whole or not at all, so its offset does not advance on failure.
		"""
		if self._type != socket.SOCK_STREAM:
			try:
				sent = self._socket.send(payload)
			except BlockingIOError:
				return 0, None
			except Exception as exc:
				return 0, exc
			if sent != len(payload):
				return 0, OSError("short datagram send")
			return sent, None

		view = memoryview(payload)
		try:
			while offset < len(payload):
				sent = self._socket.send(view[offset:])
				if sent <= 0:
					return offset, ConnectionError("syslog socket send returned no data")
				offset += sent
		except BlockingIOError:
			return offset, None
		except Exception as exc:
			return offset, exc
		return offset, None


	def _pause_for_backpressure(self):
		"""Keep the current frame pending and resume it once the socket is writable."""
		self._write_ready = False
		sock = self._socket
		if sock is None:
			return
		self._loop.call_soon_threadsafe(self._arm_writer, sock)


	def _arm_writer(self, sock):
		if self._socket is sock:
			self._loop.add_writer(sock, self._on_write)


	def _log_send_error(self, err, payload, offset):
		self._error(
			"Error when writing to syslog",
			struct_data={
				"target": self._address,
				"error": str(err),
				"message": payload[offset:].decode("utf-8", "replace"),
				"traceback": "".join(traceback.format_exception(err)),
			},
		)


	def _flush_outbound(self):
		"""Finish the in-progress frame, then queued frames.

		Stop when the socket would block. A fatal stream error keeps the active
		frame, closes the socket, and stops the flush; `_reset` rewinds that
		frame so reconnect sends it from the beginning. A datagram error is
		logged and dropped. `BlockingIOError` keeps the offset on this socket.
		"""
		while True:
			if self._unsent is None:
				if self._queue.empty():
					return
				self._unsent = self._queue.get_nowait()
				self._unsent_offset = 0

			started = self._unsent_offset
			offset, err = self._write_from(self._unsent, started)
			if err is not None and self._type == socket.SOCK_STREAM:
				self._log_send_error(err, self._unsent, offset)
				self._reset(reconnect=True)
				return
			if err is not None and offset == started:
				# TODO: During application init or restart the socket can reject sends.
				# This drops the frame and logs one error per record; keep the queue instead of flooding diagnostics.
				failed = self._unsent
				self._unsent = None
				self._unsent_offset = 0
				self._log_send_error(err, failed, started)
				continue
			if offset < len(self._unsent):
				self._unsent_offset = offset
				self._pause_for_backpressure()
				if err is not None:
					self._log_send_error(err, self._unsent, offset)
				return
			self._unsent = None
			self._unsent_offset = 0


	def _on_write(self):
		"""Mark the connection ready, register the reader, and flush queued messages.

		Steps:
			1. Cancels any pending reconnect.
			2. Removes the active writer callback and registers `_on_read`.
			3. Resumes an in-progress frame from its send offset, then drains `_queue`.
			4. On backpressure, keeps the unsent suffix and waits until the socket is writable
				before any subsequent record is sent.
		"""
		self._cancel_reconnect()
		sock = self._socket
		if sock is None:
			return
		self._loop.remove_writer(sock)
		self._loop.add_reader(sock, self._on_read)

		self.acquire()
		try:
			self._write_ready = True
			self._flush_outbound()
		finally:
			self.release()

	def _on_read(self):
		try:
			data, _ = self._socket.recvfrom(1024)
		except Exception as e:
			self._error("Error on the syslog socket", struct_data={"target": self._address, "error": str(e)})
			return

		if len(data) == 0 and self._type == socket.SOCK_STREAM:
			# Peer closed the connection; the socket would stay readable forever otherwise
			self._error("Syslog connection closed by peer", struct_data={"target": self._address})
			self._reset(reconnect=True)
		# We receive "something" ... let's ignore that!


	def emit(self, record):
		"""
		Format, frame, and transmit or buffer a log record.

		Behavior:
			- Formatting: Encodes the formatted log record as UTF-8 bytes.
			- Framing: Applies RFC 6587 octet-counting (`<byte_length> <message>`)
				for stream sockets (`SOCK_STREAM`) to safely handle multiline
				messages (e.g., tracebacks) without newline delimiter splitting.
				Datagram sockets (`SOCK_DGRAM`) remain unframed.
			- Delivery: Sends with `send` from a byte offset while `_write_ready` is True.
				A short write keeps the unsent frame suffix and is resumed before any
				later record. The message is buffered via `_enqueue` when the socket
				is not ready, a frame is already in progress, or the send fails
				before any byte of that frame is written.
		"""
		if self._reporting_error:
			return

		try:
			msg = self.format(record).encode('utf-8')
			if self._type == socket.SOCK_STREAM:
				# BSD and macOS formats end with a NUL framing delimiter. Exception
				# and stack text are appended after it, so it is not always the last byte.
				nul = msg.rfind(b'\000')
				if nul != -1 and (nul == len(msg) - 1 or msg[nul + 1:nul + 2] == b'\n'):
					msg = msg[:nul] + msg[nul + 1:]
				msg = ("{} ".format(len(msg))).encode('ascii') + msg

			if len(msg) > self._max_frame_size:
				self._error("Error, the message exceeds max_frame_size, adjust via source or service configuration", struct_data={"target": self._address, "max_frame_size": str(self._max_frame_size)})
				raise Exception

			self.acquire()
			try:
				if self._write_ready and self._unsent is None:
					offset, err = self._write_from(msg, 0)
					if err is not None and offset == 0:
						self._error("Error when writing to syslog", struct_data={"target": self._address, "error": str(err)})
						self._enqueue(msg)
					elif offset < len(msg):
						self._unsent = msg
						self._unsent_offset = offset
						self._pause_for_backpressure()
						if err is not None:
							self._error("Error when writing to syslog", struct_data={"target": self._address, "error": str(err)})
				else:
					self._enqueue(msg)
			finally:
				self.release()


		except Exception as e:
			self._error("Error when emitting to syslog", struct_data={"target": self._address, "error": str(e)})
			self.handleError(record)


	def _enqueue(self, record):
		self._queue.put(record)


_RESET_SEQ = "\033[0m"
_COLOR_SEQ = "\033[1;%dm"
_BOLD_SEQ = "\033[1m"
