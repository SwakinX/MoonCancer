import sys
import subprocess


if sys.platform.startswith("win"):
    # Don't display the Windows GPF dialog if the invoked program dies.
    try:
        SUBPROCESS_FLAG = subprocess.CREATE_NO_WINDOW  # in Python 3.7+
    except AttributeError:
        import ctypes
        SEM_NOGPFAULTERRORBOX = 0x0002  # From MSDN
        ctypes.windll.kernel32.SetErrorMode(SEM_NOGPFAULTERRORBOX)  # win32con.CREATE_NO_WINDOW?
        SUBPROCESS_FLAG = 0x8000000
else:
    SUBPROCESS_FLAG = 0


def raisefrom(exc_type, message, exc):
    raise exc_type(message) from exc


def proc_communicate_timeout(proc, timeout):
    """
    subprocess.Popen.communicate() with timeout

    :param proc: subprocess.Popen()
    :param timeout: timeout in seconds
    :return: result of proc.communicate()
    :raises: RuntimeError when timeout
    """
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as e:
        proc.kill()
        stdout, stderr = proc.communicate()
        raise RuntimeError("Command {cmd} timed out after {timeout} seconds: stdout['{stdout}'], "
                           "stderr['{stderr}']".format(cmd=proc.args, timeout=e.timeout,
                                                       stdout=stdout, stderr=stderr)) from None
    return stdout, stderr
