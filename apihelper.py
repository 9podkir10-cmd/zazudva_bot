import socks
from telebot import apihelper
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import logging

logger = logging.getLogger(__name__)


def setup_tor():
    TOR_PORTS = [9150, 9050, 9151, 9051]
    tor_working = False
    working_port = None
    
    for port in TOR_PORTS:
        try:
            test_sock = socks.socksocket()
            test_sock.set_proxy(socks.SOCKS5, "127.0.0.1", port)
            test_sock.settimeout(10)
            test_sock.connect(("api.telegram.org", 443))
            test_sock.close()
            
            apihelper.proxy = {
                'http': f'socks5h://127.0.0.1:{port}',
                'https': f'socks5h://127.0.0.1:{port}'
            }
            
            logger.info(f"Tor working port: {port}")
            tor_working = True
            working_port = port
            break
        except:
            continue
    
    if not tor_working:
        apihelper.API_URL = "https://api.telegram.org/bot{0}/{1}"
        logger.info("Using direct connection")
    return tor_working, working_port

def create_requests_session(tor_working, port):
    session = requests.Session()
    
    if tor_working and port:
        session.proxies = {
            'http': f'socks5h://127.0.0.1:{port}',
            'https': f'socks5h://127.0.0.1:{port}'
        }
    
    retries = Retry(
        total=10,
        backoff_factor=2,
        status_forcelist=[408, 429, 500, 502, 503, 504],
        allowed_methods=["HEAD", "GET", "POST", "PUT", "DELETE"],
        raise_on_status=False
    )
    
    adapter = HTTPAdapter(
        max_retries=retries,
        pool_connections=50,
        pool_maxsize=50,
        pool_block=False
    )
    
    session.mount('http://', adapter)
    session.mount('https://', adapter)
    session.timeout = 60
    
    return session