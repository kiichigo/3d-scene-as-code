"""Optional WebGPU integration test. No compiler needed."""
import numpy as np
from preview_gpu import Preview, shader_index


def main():
    cfg = [dict(prefix=None, shape='box'), dict(prefix='a', shape=None),
           dict(prefix='a/b', shape=None)]
    assert shader_index('a/b/box', cfg) == 3
    assert shader_index('ab/box', cfg) == 1
    assert shader_index('a/bb/box', cfg) == 2
    base = ' 1 0 0 0 0 1 0 0 0 0 1 0 0 0 '
    text = 'instance near' + base + '1 1\ninstance far' + base + '-1 1\n'
    p = Preview(101, 81)
    try:
        p.load(text)
        p.cam['distance'] = 5
        resources = p.pipeline, p.vertices
        for angle, name, sign in [(0, 'near', 1), (180, 'far', -1)]:
            rgba, normal, z, part = p.draw(angle, 0)
            assert p.names[part[40, 50]] == name
            np.testing.assert_allclose(z[40, 50], 3.5, atol=1e-5)
            np.testing.assert_allclose(normal[40, 50], [0, 0, sign], atol=.001)
            np.testing.assert_array_equal(rgba[:, :, 3] > 0, part > 0)
            np.testing.assert_array_equal(z > 0, part > 0)
            assert part[0, 0] == 0
        p.load(text.replace('near', 'updated'))
        assert resources == (p.pipeline, p.vertices)
        assert 'updated' in p.names
    finally:
        p.dev.destroy()
    print('WebGPU multiview OK')


if __name__ == '__main__':
    main()
