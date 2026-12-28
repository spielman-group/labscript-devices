#####################################################################
#                                                                   #
# /tests/test_rfblaster_upload.py                                   #
#                                                                   #
# Copyright 2026, JQI                                               #
# Author: Ian Spielman                                              #
#                                                                   #
# This file is part of labscript_devices, in the labscript suite    #
# (see http://labscriptsuite.org), and is licensed under the        #
# Simplified BSD License. See the license.txt file in the root of   #
# the project for the full license.                                 #
#                                                                   #
#####################################################################
import io
from unittest import mock

import labscript_utils.h5_lock, h5py
import numpy as np

import labscript_devices.RFBlaster.blacs_workers as rfblaster


def test_upload_preserves_trailing_zero_bytes():
    programs = [b'\x01\x00\x02\x00\x00', b'\x03\x00\x04']
    shot = io.BytesIO()
    with h5py.File(shot, 'w') as f:
        group = f.create_group('devices/rfblaster')
        group['TABLE_DATA'] = np.zeros(
            1, dtype=[(f'{field}{i}', float) for i in range(2)
                      for field in ('freq', 'amp', 'phase')]
        )
        for i, program in enumerate(programs):
            group[f'BINARY_CODE/DDS{i}'] = np.bytes_(program)

    worker = rfblaster.RFBlasterWorker.__new__(rfblaster.RFBlasterWorker)
    worker.device_name = 'rfblaster'
    worker.num_DDS = 2
    worker.address = 'http://board.invalid'
    worker.timeout = 1
    worker.netlogger = mock.Mock()
    with mock.patch.object(rfblaster, 'h5py', h5py, create=True), mock.patch(
        'requests.post'
    ) as post:
        worker.transition_to_buffered('rfblaster', shot, {}, fresh=True)

    assert [upload[1][1] for upload in post.call_args.kwargs['files']] == programs
