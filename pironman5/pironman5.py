import json
import time
import os
import threading
from datetime import datetime
from importlib.resources import files as resource_files
import signal

from pm_auto.pm_auto import PMAuto
from pm_auto import __version__ as pm_auto_version
from .logger import create_get_child_logger
from .utils import merge_dict, log_error
from .version import __version__ as pironman5_version
from .variants import NAME, ID, PRODUCT_VERSION, PERIPHERALS, SYSTEM_DEFAULT_CONFIG

APP_NAME = 'pironman5'
DEFAULT_DEBUG_LEVEL = 'INFO' # 'DEBUG' | 'INFO' | 'WARNING' | 'ERROR' | 'CRITICAL'

get_child_logger = create_get_child_logger(APP_NAME)
log = get_child_logger('main')
__package_name__ = __name__.split('.')[0]
CONFIG_PATH = str(resource_files(__package_name__).joinpath('config.json'))

PMDashboard = None
try:
    from pm_dashboard.pm_dashboard import PMDashboard
    from pm_dashboard import __version__ as pm_dashboard_version
except ImportError:
    pass

class Pironman5:
  
    # @log_error
    def __init__(self, config_path=CONFIG_PATH):
        self.log = get_child_logger('main')
        self._adaptive_brightness_thread = None
        self._adaptive_brightness_stop = threading.Event()
        self._last_adaptive_brightness = None

        # Load config
        # -----------------------------------------
        self.config = {
            'system': SYSTEM_DEFAULT_CONFIG,
        }
        self.config['system']['debug_level'] = DEFAULT_DEBUG_LEVEL

        self.config_path = config_path
        if os.path.exists(self.config_path):
            with open(self.config_path, 'r') as f:
                config = json.load(f)
            config = self.upgrade_config(config)
            self.config = merge_dict(self.config, config)
        with open(self.config_path, 'w') as f:
            json.dump(self.config, f, indent=4)

        # log header
        # -----------------------------------------
        log.info(f"")
        log.info(f"{'#'*60}")
        log.debug(f"Config path: {CONFIG_PATH}")

        # init PMAuto and PMDashboard
        # -----------------------------------------
        device_info = {
            'name': NAME,
            'id': ID,
            'peripherals': PERIPHERALS,
            'version': pironman5_version,
            'app_name': APP_NAME,
        }
        self.log.debug(f"Pironman5 version: {pironman5_version}")
        self.log.debug(f"Variant: {NAME} {PRODUCT_VERSION}")
        self.log.debug(f"Config: {self.config}")
        self.log.debug(f"Device info: {device_info}")
        self.log.debug(f"PM_Auto version: {pm_auto_version}")
        if PMDashboard is not None:
            self.log.debug(f"PM_Dashboard version: {pm_dashboard_version}")
        self.pm_auto = PMAuto(self.config['system'],
                              peripherals=PERIPHERALS,
                              get_logger=get_child_logger)
        if PMDashboard is None:
            self.pm_dashboard = None
            self.log.warning('PM Dashboard not found skipping')
        else:
            self.pm_dashboard = PMDashboard(device_info=device_info,
                                            database=ID,
                                            spc_enabled=True if 'spc' in PERIPHERALS else False,
                                            config=self.config,
                                            get_logger=get_child_logger)
            self.pm_auto.set_on_state_changed(self.pm_dashboard.update_status)
            self.pm_dashboard.set_on_config_changed(self.update_config)

        # Set debug level
        # -----------------------------------------
        _debug_level = self.config['system']['debug_level'].upper()
        if _debug_level not in ['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL']:
            self.log.warning(f"Invalid debug level '{_debug_level}', using default '{DEFAULT_DEBUG_LEVEL}'")
            _debug_level = DEFAULT_DEBUG_LEVEL
        self.set_debug_level(_debug_level)

    @log_error
    def set_debug_level(self, level):
        self.log.setLevel(level)
        self.pm_auto.set_debug_level(level)
        if self.pm_dashboard:
            self.pm_dashboard.set_debug_level(level)

    @log_error
    def upgrade_config(self, config):
        ''' upgrade old config to new config converting 'auto' to'system' '''
        if 'auto' in config:
            return {'system': config['auto']}
        return config

    @log_error
    def update_config(self, config):
        self.pm_auto.update_config(config['system'])
        self.config = merge_dict(self.config, config)
        with open(self.config_path, 'w') as f:
            json.dump(self.config, f, indent=4)
        if self.config['system'].get('adaptive_brightness', False):
            self._start_adaptive_brightness()
        else:
            self._stop_adaptive_brightness()

    @log_error
    def start(self):
        signal.signal(signal.SIGINT, self.signal_handler)
        signal.signal(signal.SIGTERM, self.signal_handler)
        signal.signal(signal.SIGABRT, self.signal_handler)
        self.pm_auto.start()
        self.log.info('PMAuto started')
        self._start_adaptive_brightness()
        if self.pm_dashboard:
            self.pm_dashboard.start()
            self.log.info('PmDashboard started')
        while True:
            time.sleep(1)

    @log_error
    def stop(self):
        self.log.info('Stopping Pironman5')
        self._stop_adaptive_brightness()
        self.log.info('Stopping PMAuto')
        self.pm_auto.stop()
        if self.pm_dashboard:
            self.log.info('Stopping PmDashboard')
            self.pm_dashboard.stop()
        self.log.info('Pironman5 stopped')
        # Check if there's any thread still alive
        import threading
        for t in threading.enumerate():
            if t is not threading.main_thread():
                self.log.warning(f"Thread {t.name} is still alive")
        quit()

    @log_error
    def signal_handler(self, signum, frame):
        self.log.info(f'Received signal "{signal.strsignal(signum)}", cleaning up...')
        self.stop()

    def _start_adaptive_brightness(self):
        if not self.config['system'].get('adaptive_brightness', False):
            return
        if self._adaptive_brightness_thread and self._adaptive_brightness_thread.is_alive():
            return
        self._adaptive_brightness_stop.clear()
        self._adaptive_brightness_thread = threading.Thread(
            target=self._adaptive_brightness_loop,
            name='adaptive-brightness',
            daemon=True,
        )
        self._adaptive_brightness_thread.start()

    def _stop_adaptive_brightness(self):
        if not self._adaptive_brightness_thread:
            return
        self._adaptive_brightness_stop.set()
        self._adaptive_brightness_thread.join(timeout=2)

    def _adaptive_brightness_loop(self):
        system = self.config['system']
        self.log.info(
            "Adaptive brightness enabled (day=%s, night=%s, tz=%s, lat=%s, lon=%s)",
            system.get('adaptive_brightness_day'),
            system.get('adaptive_brightness_night'),
            system.get('adaptive_brightness_timezone'),
            system.get('adaptive_brightness_latitude'),
            system.get('adaptive_brightness_longitude'),
        )
        while not self._adaptive_brightness_stop.is_set():
            brightness = self._get_adaptive_brightness_value()
            if brightness is not None and brightness != self._last_adaptive_brightness:
                self._last_adaptive_brightness = brightness
                try:
                    self.pm_auto.update_config({'rgb_brightness': brightness})
                except Exception as e:
                    self.log.exception(str(e))
            self._adaptive_brightness_stop.wait(60)

    def _get_adaptive_brightness_value(self):
        try:
            from astral import LocationInfo
            from astral.sun import sun
            try:
                from zoneinfo import ZoneInfo
            except ImportError:
                self.log.warning('zoneinfo not available, adaptive brightness disabled')
                return None

            system = self.config['system']
            tz_name = system.get('adaptive_brightness_timezone', 'Europe/Berlin')
            latitude = system.get('adaptive_brightness_latitude', 52.52)
            longitude = system.get('adaptive_brightness_longitude', 13.405)
            day_value = system.get('adaptive_brightness_day', system.get('rgb_brightness', 50))
            night_value = system.get('adaptive_brightness_night', 10)

            tz = ZoneInfo(tz_name)
            now = datetime.now(tz)
            location = LocationInfo(
                name=APP_NAME,
                region='adaptive',
                timezone=tz_name,
                latitude=latitude,
                longitude=longitude,
            )
            times = sun(location.observer, date=now.date(), tzinfo=tz)
            if times['sunrise'] <= now < times['sunset']:
                return day_value
            return night_value
        except Exception as e:
            self.log.exception(str(e))
            return None
