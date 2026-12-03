import importlib.util
import itertools
import unittest

if importlib.util.find_spec("torch") is None or importlib.util.find_spec("natten") is None:
    raise unittest.SkipTest("requires the native NATTEN model environment")

import torch
from natten.functional import natten1dav, natten1dqkrpb, natten2dav, natten2dqkrpb


def neighbors(index, length, kernel, dilation):
    positions = list(range(index % dilation, length, dilation))
    center = positions.index(index)
    first = min(max(center - kernel // 2, 0), len(positions) - kernel)
    return positions[first:first + kernel]


def reference_1d(query, key, bias, value, kernel, dilation):
    length = query.shape[2]
    logits, outputs = [], []
    for i in range(length):
        indices = neighbors(i, length, kernel, dilation)
        scores = torch.stack([
            (query[:, :, i] * key[:, :, j]).sum(-1) + bias[:, (j - i) // dilation + kernel - 1]
            for j in indices
        ], dim=-1)
        logits.append(scores)
        outputs.append(sum(scores.softmax(-1)[:, :, n, None] * value[:, :, j]
                           for n, j in enumerate(indices)))
    return torch.stack(logits, dim=2), torch.stack(outputs, dim=2)


def reference_2d(query, key, bias, value, kernel, dilation):
    height, width = query.shape[2:4]
    logits, outputs = [], []
    for i in range(height):
        row_logits, row_outputs = [], []
        for j in range(width):
            indices = list(itertools.product(neighbors(i, height, kernel, dilation),
                                             neighbors(j, width, kernel, dilation)))
            scores = torch.stack([
                (query[:, :, i, j] * key[:, :, x, y]).sum(-1)
                + bias[:, (x - i) // dilation + kernel - 1, (y - j) // dilation + kernel - 1]
                for x, y in indices
            ], dim=-1)
            row_logits.append(scores)
            row_outputs.append(sum(scores.softmax(-1)[:, :, n, None] * value[:, :, x, y]
                                   for n, (x, y) in enumerate(indices)))
        logits.append(torch.stack(row_logits, dim=2))
        outputs.append(torch.stack(row_outputs, dim=2))
    return torch.stack(logits, dim=2), torch.stack(outputs, dim=2)


class NativeCPUConformanceTests(unittest.TestCase):
    def setUp(self):
        threads = torch.get_num_threads()
        self.addCleanup(torch.set_num_threads, threads)
        torch.set_num_threads(2)
        generator = torch.random.fork_rng(devices=[])
        generator.__enter__()
        self.addCleanup(generator.__exit__, None, None, None)

    def test_forward_against_independent_reference(self):
        torch.manual_seed(1729)
        for dimensions, kernel, dilation, dtype in itertools.product(
                (1, 2), (3, 5), (1, 2), (torch.float32, torch.float64)):
            with self.subTest(dimensions=dimensions, kernel=kernel, dilation=dilation, dtype=dtype):
                shape = (1, 2) + (11,) * dimensions + (8,)
                query, key, value = [torch.randn(shape, dtype=dtype) for _ in range(3)]
                bias = torch.randn((2,) + (2 * kernel - 1,) * dimensions, dtype=dtype)
                qk = natten1dqkrpb if dimensions == 1 else natten2dqkrpb
                av = natten1dav if dimensions == 1 else natten2dav
                reference = reference_1d if dimensions == 1 else reference_2d
                expected_scores, expected_values = reference(query, key, bias, value, kernel, dilation)
                actual_scores = qk(query, key, bias, kernel, dilation)
                actual_values = av(actual_scores.softmax(-1), value, kernel, dilation)
                tolerance = 1e-5 if dtype == torch.float32 else 1e-10
                torch.testing.assert_close(actual_scores, expected_scores, rtol=tolerance, atol=tolerance)
                torch.testing.assert_close(actual_values, expected_values, rtol=tolerance, atol=tolerance)

    def test_backward_gradcheck(self):
        torch.manual_seed(1730)
        for dimensions, dilation in itertools.product((1, 2), (1, 2)):
            with self.subTest(dimensions=dimensions, dilation=dilation):
                shape = (1, 1) + (6,) * dimensions + (2,)
                query, key, value = [torch.randn(shape, dtype=torch.float64, requires_grad=True)
                                     for _ in range(3)]
                bias = torch.randn((1,) + (5,) * dimensions, dtype=torch.float64, requires_grad=True)
                qk = natten1dqkrpb if dimensions == 1 else natten2dqkrpb
                av = natten1dav if dimensions == 1 else natten2dav
                self.assertTrue(torch.autograd.gradcheck(
                    lambda q, k, b: qk(q, k, b, 3, dilation),
                    (query, key, bias), fast_mode=True))
                attention = torch.randn(shape[:-1] + (3 ** dimensions,),
                                        dtype=torch.float64, requires_grad=True)
                self.assertTrue(torch.autograd.gradcheck(
                    lambda a, v: av(a, v, 3, dilation),
                    (attention, value), fast_mode=True))


if __name__ == "__main__":
    unittest.main(verbosity=2)
